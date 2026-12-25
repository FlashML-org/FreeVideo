"""The model code FreeVideo runs (the pinned VDN source with its patched Diffusers) as one checked package.

The package comes with FreeVideo, beside this file; only where it is missing or damaged there is it downloaded. A new
installation unpacks it into a folder of its own, vendor/vdn-<id>, and needs neither Git nor a network for it. An installation made
from the Git checkouts keeps them: vendor/vdn is used as long as it holds the pinned version, also after going back.
A Mac always uses the checkouts: earlier versions ask Git about them for every video there.
scripts/build_model_code.py makes the package from the commits in dependencies.json; model_code.json names it.
"""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tarfile
import time

from .long_paths import io_path

LISTING = '.freevideo-source.json'
# The archive as text in a .json file: an installed version takes only such names from an update (freevideo_source_bootstrap).
CARRIED = Path(__file__).with_name('model_code.tar.gz.json')
# What add_vdn imports; a folder without them is not the model code, whatever else it holds.
NEEDED = ('src/models/hybrid_attention.py', 'diffusers/src/diffusers/__init__.py')
NAME = re.compile(r'[A-Za-z0-9_.+-]+(/[A-Za-z0-9_.+-]+)*')
RESERVED = re.compile(r'con|prn|aux|nul|com[0-9]|lpt[0-9]', re.I)
MAX_FILE = 64 * 2**20


def package():
    """What model_code.json says of the package, or None in a version that names none and on a Mac."""
    if sys.platform == 'darwin':
        return None
    try:
        value = json.loads(io_path(Path(__file__).with_name('model_code.json')).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    return value if value.get('sha256') else None


def carried(pack):
    """The archive that came with this version, or None where it is not there as published."""
    try:
        data = base64.b64decode(json.loads(io_path(CARRIED).read_text(encoding='ascii'))['data'], validate=True)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return data if hashlib.sha256(data).hexdigest() == pack['sha256'] else None


def packaged_folder(root, pack):
    return Path(root) / 'vendor' / ('vdn-' + pack['listing_sha256'][:8])


def folder(root, pack=None):
    """Where this installation's model code is, or where setup puts it. Reads the disk only; starts nothing."""
    root, pack = Path(root), pack or package()
    checkout = root / 'vendor' / 'vdn'
    if pack is None:
        return checkout
    own = packaged_folder(root, pack)
    if io_path(own / LISTING).is_file():
        return own
    from . import network
    try:
        if (network.stored_head(checkout) == pack['vdn'] and io_path(checkout / 'diffusers' / '.git' / 'HEAD').is_file()
                and all(io_path(checkout / name).is_file() for name in NEEDED)):
            return checkout
    except (OSError, ValueError):
        pass
    return own


def safe_name(name):
    """A file name every system can keep: Windows drops a dot at the end and has names of its own (aux.py, con)."""
    return bool(NAME.fullmatch(name)) and not any(part.endswith('.') or RESERVED.fullmatch(part.partition('.')[0]) for part in name.split('/'))


def _digest(path):
    value = hashlib.sha256()
    with io_path(path).open('rb') as stream:
        while block := stream.read(2**20):
            value.update(block)
    return value.hexdigest()


def listing(root, pack=None):
    """The checked list of files of an unpacked package, or None where the folder is not this version's package."""
    pack = pack or package()
    if pack is None:
        return None
    try:
        data = io_path(Path(root) / LISTING).read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return None
    return json.loads(data) if hashlib.sha256(data).hexdigest() == pack['listing_sha256'] else None


def _seen(root):
    """The times of the checked files, beside the folder: inside it they would be part of what a finished video is found
    again by (result_cache), which would then change whenever they are written."""
    return Path(root).with_name(Path(root).name + '.seen.json')


def changed(root, value):
    """The listed files that are missing or hold something else.

    A file with the size and time it had when its content was last checked is taken as unchanged, as Git does; only
    the others are read.
    """
    root = Path(root)
    try:
        seen = json.loads(io_path(_seen(root)).read_text(encoding='utf-8'))
        if not isinstance(seen, dict):
            seen = {}
    except (OSError, ValueError):
        seen = {}
    found, fresh = [], {}
    for name, (size, sha256) in value['files'].items():
        try:
            status = io_path(root / name).stat()
            if status.st_size != size or status.st_mtime_ns != seen.get(name) and _digest(root / name) != sha256:
                found.append(name)
                continue
        except OSError:
            found.append(name)
            continue
        fresh[name] = status.st_mtime_ns
    fresh = {**{name: at for name, at in seen.items() if name not in found}, **fresh}     # `value` may name a part of the files
    if fresh != seen:
        temporary = io_path(_seen(root).with_suffix('.%d' % os.getpid()))
        try:
            temporary.write_text(json.dumps(fresh), encoding='utf-8')
            os.replace(temporary, io_path(_seen(root)))
        except OSError:
            pass  # A folder that cannot be written to is only read in full the next time.
    return found


def revisions(root, dependencies, **options):
    """[(folder, what it is, what it should be, changed content)] for the VDN source and its Diffusers, from the
    package's list or from Git."""
    root = Path(root)
    wanted = dependencies['vdn']['commit'], dependencies['diffusers']['patched_tree']
    value = listing(root)
    if value is not None:
        names = changed(root, value)
        inner = [name for name in names if name.startswith('diffusers/')]
        return [(root, value['vdn'], wanted[0], [name for name in names if name not in inner]),
                (root / 'diffusers', value['diffusers_tree'], wanted[1], inner)]
    from . import network
    rows = []
    for checkout, revision, expected in ((root, 'HEAD', wanted[0]), (root / 'diffusers', 'HEAD^{tree}', wanted[1])):
        observed, dirty = network.repository_state(str(checkout), 'git', None, revision, **options)
        rows.append((checkout, observed, expected, dirty))
    return rows


def unpack(archive, target, pack):
    """Every file of the checked archive (its path or its bytes) into a new folder, each compared with the list; nothing else is written."""
    target = Path(target)
    io_path(target).mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(archive), mode='r:gz') if isinstance(archive, bytes) else tarfile.open(io_path(archive), 'r:gz') as tar:
        first = tar.next()
        if first is None or first.name != LISTING or not first.isreg() or first.size > MAX_FILE:
            raise ValueError('The model code package does not begin with its list of files')
        data = tar.extractfile(first).read()
        if hashlib.sha256(data).hexdigest() != pack['listing_sha256']:
            raise ValueError('The list of files in the model code package is not the published one')
        value = json.loads(data)
        waiting = dict(value['files'])
        while (member := tar.next()) is not None:
            size, sha256 = waiting.pop(member.name, (None, None))
            if size is None or not member.isreg() or member.size != size or not safe_name(member.name):
                raise ValueError('Unexpected entry in the model code package: ' + member.name[:200])
            content = tar.extractfile(member).read()
            if hashlib.sha256(content).hexdigest() != sha256:
                raise ValueError('Damaged file in the model code package: ' + member.name)
            path = io_path(target / member.name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        if waiting:
            raise ValueError('The model code package lacks %d files' % len(waiting))
    # Last: folder() takes a folder with the list for a complete one.
    io_path(target / LISTING).write_bytes(data)


def candidates(plan, pack, env=None):
    """The published file on GitHub (and its mirror) and on ModelScope, in the order this network answers best."""
    from . import network
    rows = network.urls(plan, 'github', pack['url'], env)
    own = [('modelscope', pack['modelscope_url'])]
    mainland = network.ordered(plan, 'pypi')[0] != 'official'
    return own + rows if mainland else rows + own


def _copy(source, target, pack):
    """The unpacked folder copied; its list of files last, once every file was compared, for folder() takes a folder with it for whole."""
    source, target = Path(source), Path(target)
    shutil.copytree(io_path(source), io_path(target), copy_function=shutil.copyfile, ignore=lambda folder, names: {LISTING} & set(names))
    wrong = [name for name, (_, sha256) in listing(source, pack)['files'].items() if _digest(target / name) != sha256]
    if wrong:
        raise OSError('%d files of the model code were not copied whole' % len(wrong))
    shutil.copyfile(io_path(source / LISTING), io_path(target / LISTING))


def _no_copy(source, target):
    raise OSError('held')       # the folder in use stays where it is


def put(partial, target, pack):
    """The unpacked folder in place of `target`. A folder that is there holds changed files, which may be the user's: it stays
    beside the new one, as with a Git checkout, and goes back when the new one cannot be put there."""
    from . import network
    old = None
    if io_path(target).exists():
        old = target.with_name('%s.replaced-%d' % (target.name, time.time_ns()))
        try:
            network.rename_when_released(target, old, copy=_no_copy)
        except OSError as error:
            raise ValueError('FreeVideo could not rename the model code folder %s to replace it. Close programs that '
                             'use this folder, then retry installation. The folder was left unchanged.' % target) from error
    try:
        network.rename_when_released(partial, target, copy=lambda source, destination: _copy(source, destination, pack))
    except BaseException as error:
        if old is not None:
            try:
                network.rename_when_released(old, target, copy=_no_copy)
            except OSError:
                raise ValueError('FreeVideo could not put the new model code in %s, and the previous files are now in %s. Close '
                                 'programs that use these folders, then retry installation.' % (target, old)) from error
        if isinstance(error, OSError):
            raise ValueError('FreeVideo could not put the new model code in %s. Close programs that use this folder, then retry '
                             'installation.%s' % (target, ' The folder was left unchanged.' if old is not None else '')) from error
        raise
    for path in io_path(target.parent).glob(target.name + '.replaced-*') if old is not None else ():
        if path.name != old.name and re.fullmatch(re.escape(target.name) + r'\.replaced-\d+', path.name) and not path.is_symlink():
            _remove(path)


def serve_earlier(root, source):
    """Before the installation goes over to `source`, another version's engine code. One from before the package looks for the
    model code in vendor/vdn only: it gets a copy there. Nothing is downloaded, and a folder that is there is left alone, unless its
    download stopped midway: the earlier version cannot make a video with that, so it goes beside the copy.

    Its own setup, when the person has it repair the installation, takes nothing but a checkout it made itself. The copy names the
    source as one does, so that setup sets it aside and downloads its checkout instead of stopping (network.foreign_checkout)."""
    root, pack = Path(root), package()
    engine, plain = Path(source) / 'freevideo_engine', root / 'vendor' / 'vdn'
    if pack is None or io_path(engine / 'model_code.py').is_file() or all(io_path(plain / name).is_file() for name in NEEDED):
        return
    own = packaged_folder(root, pack)
    value = listing(own, pack)
    if value is None:
        return
    wanted = json.loads(io_path(engine / 'dependencies.json').read_text(encoding='utf-8'))
    if (wanted['vdn']['commit'], wanted['diffusers']['patched_tree']) != (value['vdn'], value['diffusers_tree']):
        raise ValueError('That version needs other model code than this installation has. Nothing was changed.')
    partial = plain.with_name('vdn.partial-%d' % time.time_ns())
    try:
        _copy(own, partial, pack)
        io_path(partial / '.git').mkdir()
        io_path(partial / '.git' / 'config').write_text('[remote "origin"]\n\turl = %s\n' % wanted['vdn']['url'], encoding='utf-8')
        put(partial, plain, pack)
    finally:
        _remove(partial)


def _remove(folder):
    from . import network
    try:
        if io_path(folder).exists():
            network.remove_tree(folder)
    except OSError:
        pass  # Held by another program; a later run tries again.


def prepare(root, *, plan=None, env=None):
    """This installation's model code, unpacked where it is missing or changed; returns its folder."""
    from . import network
    root, pack = Path(root), package()
    target = folder(root, pack)
    if pack is None or target.name == 'vdn':
        return target
    value = listing(target, pack)
    if value is not None and not changed(target, value):
        return target
    data, archive = carried(pack), root / 'downloads' / pack['file']
    if data is None:
        plan = network.installed_plan(env) if plan is None else plan
        network.download(candidates(plan, pack, env), archive, pack['sha256'], network=plan, env=env, size=pack['bytes'],
                         category='model-code', replace_wrong=True)
    for stale in io_path(target.parent).glob(target.name + '.partial-*'):
        _remove(stale)
    partial = target.with_name('%s.partial-%d' % (target.name, time.time_ns()))
    try:
        unpack(archive if data is None else data, partial, pack)
        put(partial, target, pack)
    finally:
        _remove(partial)        # still there when it was copied, or not needed
    try:
        io_path(archive).unlink()
    except OSError:
        pass
    print('Model code unpacked: ' + target.name, file=sys.stderr, flush=True)
    return target
