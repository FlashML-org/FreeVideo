"""User-requested cleanup of this installation's disposable package downloads.

Never walks model folders, environments, outputs or imported offline packages.
uv owns its cache format and locking; removal of that cache goes through uv.
"""
import errno
import json
import logging
import os
from pathlib import Path
import shutil
import stat
import sys
import threading

from .environments import uv_folder
from .locking import runtime_lock
from .storage import fingerprint
from .long_paths import io_path, resolved, plain
from .runtime_alias import is_junction, checked_real_path, AliasUnavailable


def root_path(root, path):
    """Resolve a selected root, keeping candidate redirects visible to lstat."""
    chosen, path = io_path(checked_real_path(root)).absolute(), io_path(checked_real_path(path)).absolute()
    root = resolved(chosen)
    try:
        path = root / path.relative_to(chosen)
    except ValueError:
        pass  # A caller may already supply the physical candidate path.
    return root, path


def local_path(root, path):
    """Refuse redirected cache roots, including Windows junctions."""
    try:
        root, path = root_path(root, path)
        path.relative_to(root)
        current = path
        while current != root:
            info = current.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                return False
            current = current.parent
        return True
    except (OSError, ValueError):
        return False


def cache_bytes(path):
    """Estimate reclaimable storage, counting cache-only hardlinks just once."""
    selected = Path(path)
    path = checked_real_path(path)
    path = resolved(path) if path != selected else io_path(path)
    inodes = {}
    def unreadable(error):
        raise error
    for directory, folders, files in os.walk(path, followlinks=False, onerror=unreadable):
        for name in [*folders, *files]:
            if '.replaced-' in name:
                raise ValueError('Cache contains a retained original; retained.')
            item = Path(directory) / name
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode):
                # uv uses internal symlinks. External redirects are not ours.
                if not item.resolve().is_relative_to(path):
                    raise ValueError('Cache contains an external link; retained.')
                if name in folders:
                    folders.remove(name)
            elif getattr(info, 'st_file_attributes', 0) & 0x400:
                raise ValueError('Cache contains a redirected folder; retained.')
            elif stat.S_ISREG(info.st_mode):
                key = info.st_dev, info.st_ino
                row = inodes.setdefault(key, [info.st_size, info.st_nlink, 0])
                row[2] += 1
    return sum(size for size, links, inside in inodes.values() if links <= inside)


def uv_path(root):
    selected = Path(root)
    root = checked_real_path(root)
    root = resolved(root) if root != selected else io_path(root)
    relative = ('uv.exe' if os.name == 'nt' else 'uv' if sys.platform == 'darwin'
                else uv_folder() + '/uv')
    path = root / 'tools' / relative
    return Path(plain(path)) if local_path(root, path) and path.is_file() else None


# Above this the package cache is a second whole copy of what is installed, as on a disk without hard links;
# with them it holds some tens of MB of its own, and what it shares with the environments is freed by nobody.
CACHE_COPIED = 2 ** 30


def cache_is_a_copy(root):
    """Whether the package cache takes its whole size a second time. One that cannot be looked through is left, and on a Mac
    each: its file system copies without taking the room twice, and nothing here can tell."""
    cache = Path(root) / 'downloads' / 'uv-cache'
    if sys.platform == 'darwin':
        return False
    try:
        return local_path(root, cache) and cache.is_dir() and cache_bytes(cache) > CACHE_COPIED
    except (OSError, ValueError):
        return False


USED_UP = '.used-up'         # a folder on its way out: half of one is never taken for a whole one


def used_up(root, toolkits, manifest):
    """[path] of what only the build on Linux reads, once it has done its work: the CUDA archives and their unpacked
    pieces when the toolkit put together from them is whole, and the objects of SageAttention's build when its package is kept.
    Its source stays: a newer compiler or PyTorch builds it again, and that must not need GitHub."""
    root, found = Path(root), []
    for cuda, spec in toolkits.items():
        toolkit = root / 'tools' / ('cuda-' + cuda)
        try:
            whole = (json.loads((toolkit / '.freevideo-toolkit.json').read_text(encoding='utf-8')) == spec
                     and all((toolkit / name).stat().st_size for name in spec['required_files']))
        except (OSError, ValueError):
            continue
        if whole:
            for component in spec['components'].values():
                archive = Path(component['relative_path']).name
                found += [root / 'downloads' / archive, root / 'tools' / 'cuda-components' / archive.removesuffix('.tar.xz')]
    if manifest is not None:
        # From the source that came with FreeVideo, and from the Git checkout of an earlier version.
        sources = [root / 'vendor' / 'SageAttention', *sorted((root / 'vendor').glob('SageAttention-*'))]
        try:
            record = json.loads(Path(manifest).read_text(encoding='utf-8'))
            built = (Path(manifest).parent / record['filename']).stat().st_size == record['bytes']
        except (OSError, ValueError, KeyError, TypeError):
            built = False
        for source in sources if built else ():
            if (source / '.freevideo-build.json').is_file():
                found += [source / 'build', *sorted(source.glob('build.previous-*'))]
    found += [path.with_name(path.name + USED_UP) for path in found]        # a deletion that was stopped
    return [path for path in found if os.path.lexists(path) and local_path(root, path)]


def drop_used_up(root, toolkits, manifest):
    """Delete it; what cannot go now goes after the next setup."""
    for path in used_up(root, toolkits, manifest):
        if not os.path.lexists(path):
            continue        # gone with the one before it
        try:
            if path.is_dir():
                gone = path
                if not path.name.endswith(USED_UP):
                    gone = path.with_name(path.name + USED_UP)
                    if os.path.lexists(gone):
                        shutil.rmtree(gone)
                    path.rename(gone)
                shutil.rmtree(gone)
            else:
                path.unlink()
        except OSError as error:
            logging.warning('[FreeVideo] Not deleted after setup: %s (%s)', path.name, type(error).__name__)
    try:
        (Path(root) / 'tools' / 'cuda-components').rmdir()          # only an empty one
    except OSError:
        pass


def scan(root):
    try:
        root = checked_real_path(root)
    except AliasUnavailable:
        return dict(root=plain(root), cache=None, wheels=[], bytes=0)
    from .torch_download import catalog
    root = resolved(root)
    plan = dict(root=plain(root), cache=None, wheels=[], bytes=0)
    cache = root / 'downloads' / 'uv-cache'
    if uv_path(root) and local_path(root, cache) and cache.is_dir():
        try:
            size = cache_bytes(cache)
        except (OSError, ValueError):
            pass  # Uncertain ownership is not permission to delete it.
        else:
            if size:
                plan['cache'] = dict(bytes=size, path=plain(cache))
                plan['bytes'] += size
    for row in catalog():
        path = root / 'downloads' / 'torch-wheels' / row['filename']
        if not local_path(root, path):
            continue
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != row['bytes']:
            continue
        stamp = fingerprint(path)
        if 'change_time_ns' in stamp and stamp['change_time_ns'] is None:
            continue
        plan['wheels'].append(dict(path=plain(path), stamp=stamp, bytes=info.st_size))
        plan['bytes'] += info.st_size
    return plan


def clean(plan):
    from . import processes
    from .torch_download import catalog
    # Authenticate the entire saved plan before taking leases or changing files.
    selected = checked_real_path(plan['root'])
    cache = plan.get('cache')
    cache_path = checked_real_path(cache['path']) if cache else None
    wheels = [(row, checked_real_path(row['path'])) for row in plan['wheels']]
    root = resolved(selected)
    cache_path = root_path(selected, cache_path)[1] if cache else None
    wheels = [(row, root_path(selected, path)[1]) for row, path in wheels]
    released = skipped = in_use = 0
    # Other launchers and CLI installers also hold these leases. Do not race
    # package installation, generation or a resumed download from another UI.
    with runtime_lock(root / 'setup.lock', inherit=False), \
            runtime_lock(root / 'engine.lock', inherit=False), \
            runtime_lock(root / 'launcher' / 'host-setup.lock', inherit=False):
        cache = plan.get('cache')
        if cache:
            path, uv = root / 'downloads' / 'uv-cache', uv_path(root)
            if plain(path) != plain(cache_path) or not uv or not local_path(root, path):
                raise ValueError('Package cache changed; check storage again.')
            before = cache_bytes(path)  # Recheck redirects before invoking uv.
            result = processes.run([plain(uv), 'cache', 'clean', '--cache-dir', plain(path)],
                                   capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120)
            if result.returncode:
                raise RuntimeError(result.stderr or 'Package cache cleanup did not complete.')
            after = cache_bytes(path) if path.exists() else 0
            released += max(0, before - after)
        allowed = {plain(root / 'downloads' / 'torch-wheels' / row['filename'])
                   for row in catalog()}
        for row, path in wheels:
            try:
                if (plain(path) not in allowed or not local_path(root, path) or path.stat().st_nlink != 1
                        or fingerprint(path) != row['stamp']):
                    skipped += 1
                    continue
                path.unlink()
                released += row['bytes']
            except OSError as error:
                skipped += 1
                # Windows answers 5 for a file that is mapped by a running program, 32 or 33 for one that is open.
                in_use += (getattr(error, 'winerror', None) in (5, 32, 33)
                           or error.errno in (errno.EBUSY, getattr(errno, 'ETXTBSY', errno.EBUSY)))
    # `in_use` only when every file that stayed is one: a changed file is to be checked again.
    return dict(released_bytes=released, skipped=skipped, **(dict(in_use=in_use) if in_use and in_use == skipped else {}))


class Cleaner:
    def __init__(self):
        self.state = dict(status='idle', bytes=0, error='')
        self.thread = None
        self.plan = None

    @property
    def busy(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, root, *, remove=False):
        if self.busy:
            return
        try:
            root = checked_real_path(root)
        except AliasUnavailable as error:
            from .failure_details import redacted_launcher_error
            self.state = dict(status='error', bytes=0, error=redacted_launcher_error(str(error)))
            return
        root = plain(resolved(root))
        if remove and (not self.plan or self.plan['root'] != root):
            raise ValueError('Check storage in the selected installation first.')
        plan = self.plan
        self.state = dict(status='cleaning' if remove else 'scanning', bytes=0, error='')
        def work():
            from .failure_details import redacted_launcher_error
            try:
                if remove:
                    result = clean(plan)
                    self.plan = None
                    self.state = dict(status='complete', bytes=0, error='', **result)
                else:
                    self.plan = scan(root)
                    self.state = dict(status='ready', bytes=self.plan['bytes'], error='')
            except BlockingIOError:
                self.state = dict(status='busy', bytes=0, error='')
            except Exception as error:
                from .package_cleanup import failure_reason
                # The code picks the sentence; the redacted text stays for "Copy details" and the report.
                self.state = dict(status='error', bytes=0, reason=failure_reason(error),
                                  error=redacted_launcher_error(str(error)))
        # If the window closes, finish the current tool operation and release
        # its leases before Python exits; do not abandon a half-cleaned cache.
        self.thread = threading.Thread(target=work, name='freevideo-storage')
        self.thread.start()
