"""What uninstalling FreeVideo would take away: a list with sizes. Nothing here deletes or writes.

An installation is several places (places), and in most of them lie things of the person beside those of the program. So nothing is
listed for being in a folder of ours: a name is on the lists below, or a model file is one that FreeVideo's own catalogues name, or
it stays and is told as such (`left`). Three kinds, each file in one of them:

    program    the environments, the models, what was computed or noted for them, and the keys other devices connect with
    settings   what was set up, the characters and conversations, and the canvases
    works      the videos and pictures, what was uploaded for them, and what going on with them needs

`private-store` says which uploads a kept work or canvas uses. Without it the next installation would take them for unused and
clean them up after a week, so it goes only where both the settings and the works go (BOTH); it counts with the works.

A person may well have the same published model, or keep a film of their own beside ours: what is in the files folder is taken for
ours by a record or by the name FreeVideo gives, never for its place. What cannot be made out stays.

A link is never followed. A file with another name somewhere outside the list frees nothing and is not counted."""
import argparse
import json
import os
from pathlib import Path
import re
import stat

from . import installed_files
from .long_paths import io_path, plain, resolved
from .runtime_alias import is_junction

PROGRAM, SETTINGS, WORKS, BOTH = 'program', 'settings', 'works', 'both'
KINDS = PROGRAM, SETTINGS, WORKS

# The engine folder (FreeVideo-engine), by the names in it. A new one that is not here is left behind: tests/test_uninstall.py
# looks through the source for names that are not.
ENGINE = {
    PROGRAM: ('envs', 'python', 'runtime', 'source', 'tools', 'vendor', 'wheels', 'torch-wheels', 'downloads', 'large-packages', 'uv-cache', 'updates', 'launcher',
              'agent', 'sessions', 'setup-runs', 'logs', 'tmp', 'install-temp', 'cache', 'cards', 'kernel-cache', 'derived-cache', 'input-cache', 'sampling-cache',
              'release-media', 'tuning', 'diagnostics', 'measurement', 'prompt-vlm-runs', 'image-failure-reports', '.freevideo', '.gitignore', 'machine.json',
              'verified-models.json', 'verified-cache.json', 'prepared-cache.json', 'file-hash-receipts.json', 'local-model-scan.json', 'local-build.json', 'uninstall.json', 'uninstall-list.json',
              'kernel-capabilities.json', 'compiled-modules.json', 'resource-history.sqlite3', 'compatibility.sqlite3', 'encoder-workspace.json', 'startup-prewarm.json', 'speed-history.jsonl', 'downloads.jsonl',
              'upscale-times.json', 'download-speed.json', 'download-shares', 'download-mirror.json', 'download-list-checks.json', 'download-places.json', 'video-model-places.json', 'model-queue.json', 'model-shelf.json',
              'model-downloader.stop', 'model-downloader.log', 'image-download-reports', 'weights-used.json', 'comfy-host-stats.json', 'model-upgrade-plan.json', 'precompile.json', 'precompile.log', 'precompile.stop', 'precompile_state.json', 'accel-switches.json',
              'accel-changing', 'idle-models.json', 'one-base.json', 'last-exit.json', 'last-video-model.json', 'lent-cards.json', 'loop-stalls.json', 'length-limit-assumed.json',
              'lora-fingerprints.json', 'check-receipt.json', 'portable-verified.json', 'prompt-vlm-report.json', 'prompt-vlm-check-counts.json', 'dubbing-report.json',
              'video-warm.json', 'video-warm-fast.log', 'video-warm-fast-request.json', 'video-warm-fast-result.json'),
    SETTINGS: ('user-data', 'canvas', 'skills', 'plugins', 'plugin-code', 'accel.json', 'accel.json.kept', 'added-loras.json', 'lora-triggers.json', 'encoder-paths.yaml', 'download-settings.json', 'optimization.json',
               'resource-settings.json', 'output-settings.json', 'preview-settings.json', 'prompt-english.json', 'awake-settings.json', 'image-model.json', 'video-model.json', 'comfy-launcher.json', 'comfy-launcher.previous.json'),
    WORKS: ('chains', 'continuations', 'library-tags.json', 'private'),       # `private`: the private folder, sealed (private_folder)
    BOTH: ('private-store',),
}
# Written beside another file and given its name at the end (monitoring.save), a lock, or what SQLite keeps beside a database.
BESIDE = re.compile(r'(?P<name>.+?)(?:\.[a-z0-9_]{6,12}\.tmp|\.tmp|\.lock|-wal|-shm|-journal|\.previous)')
UNREAD = re.compile(r'accel-unreadable-\d+\.json')       # a copy of saved levels that could not be read
LOCK = re.compile(r'[a-z0-9-]+\.lock|engine-install[a-z0-9.-]*|\.removing')
MODELS = 'models', 'prepared'           # the program's, file by file: a person may have put one of their own in
# What setup downloads: a file of another name in `downloads` is one that a person put there.
DOWNLOADED = re.compile(r'(?:uv-cache|huggingface|torch-wheels|install-temp|large-packages|gcc-[a-z0-9-]+|uv-windows\.zip|uv\.tar\.gz|MinGit-[\d.]+\.zip|\.[a-z-]+'
                        r'|[a-z0-9_]+-(?:linux|windows)-(?:x86_64|sbsa)-[\d.]+-archive\.(?:tar\.xz|zip)|[A-Za-z0-9_.+]+-[\w.+-]+\.whl)(?:\.(?:partial|lock|tmp)[\w.-]*)?')
# A set of files computed here. Its folder is named by what it was made of, and nothing else is ever put in.
MADE = re.compile(r'(?:vdn-online-lora-[0-9a-f]{24}|adaln-tables-v\d+-[0-9a-f]{24})(?:\.aside)?|used-by')
MADE_IN = re.compile(r'(?:.*/)?(?:subtitles/unpacked/[0-9a-f]{12}/.+|prompt-vlm/[0-9a-f]{40}/verified\.json|vdn/image-model\.json)', re.S)
# Beside a model file: notes about it, and one that is not whole yet. What a repair put aside may be the person's: it stays.
NOTES = re.compile(r'(?P<name>.+?)(?:\.(?:partial|part|fv-new|importing|repairing|restoring|removing|unpacked)(?:-[0-9a-f]+)?)?(?:\.source\.json|\.metadata|\.lock)?')
# What plugins have in the folder of the models: put there by them alone, each in a folder of its own name.
FETCHED = re.compile(r'plugin-models/[^/]+__[^/]+/.+|plugin-files/[0-9a-f]{64}/.+', re.S)
# The packages that were fetched for a plugin, in its folder: the program's, and fetched again when it is there again.
PACKAGES = re.compile(r'\.deps(?:-.*|\.lock)?|node_modules|__pycache__')
NOTE = '模型包使用说明.txt'            # what a package of models says to its reader
KNOWN_NOTES = 'download-verified.json', 'model-pack.json', 'receipt.json', '.placeholder'

# The files folder (FreeVideo-files, or a ComfyUI): the names FreeVideo gives, by the folder in `output` they are in. For uploads
# private_store has them.
RUN, HEX = r'\d{4}-\d{2}-\d{2}/[0-9a-f]{32}/.+', r'(?:[0-9A-Za-z_-]*[0-9a-f]{8}|j[0-9a-f]{12}-[0-9a-f]{4})'      # a voice has the job's name and four more
PICTURES = r'(?:image-\d{8}-\d{6}-\d{2}|[0-9a-f]{32})\.[^/]+|image-(?:records|models)\.json(?:\.[^/]+)?|\.[a-z][a-z-]*(?:\.json)?(?:/.+)?'
OUTPUT = tuple((folder, re.compile(names, re.S)) for folder, names in (
    ('FreeVideo', RUN + r'|\.[a-z][a-z-]*(?:\.json)?(?:/.+)?'),
    ('freevideo-image', PICTURES),
    ('plugin-files', r'\d{4}-\d{2}-\d{2}/[0-9a-f]{32}/.+|\.(?:jobs\.json|running/.+)'),
    ('freevideo-speech', r'\.?[0-9a-f]{32}\.[^/]+'),
    *((name, HEX + r'(?:\.[^/]+|/.+)') for name in ('freevideo-music', 'freevideo-sound', 'freevideo-stems', 'freevideo-stems-saved', 'freevideo-voice'))))
# Beside the uploads in `input`: the pictures that were made (those in `output` are copies), and what was dubbed.
INPUT = re.compile(r'freevideo-image/(?:%s)|freevideo-dubbing/[0-9a-f]{12}/.+' % PICTURES, re.S)
CARRIED = re.compile(r'default/freevideo/(?:guide|prompt-draft)\.json')          # in `user`, as 0.6 kept them
RECORDS = re.compile(r'(?:jobs-journal|image-records|image-models)\.json')
TALKS = '.agent'                        # in output/FreeVideo: characters, conversations, long videos in the making


class NotOurs(ValueError):
    """The folder is not an installation of FreeVideo that says so itself: nothing is listed. `reason` is a word for the page."""
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _link(entry):
    info = entry.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400) or is_junction(entry)


def _names(folder):
    """What is in a folder. One that is a link is not looked into: whoever made it keeps something of theirs there. One that may not
    be read is not an empty one: it stands for what is in it, here and in _files."""
    try:
        there = sorted(io_path(folder).iterdir()) if not _link(io_path(folder)) else []
        return there if not there or _told(there[0]) else [io_path(folder)]
    except FileNotFoundError:
        return []
    except PermissionError:
        return [io_path(folder)]


def _told(path):
    """Whether more than its name can be known of what is in a folder: another's folder may list its names and no more."""
    try:
        path.lstat()
    except PermissionError:
        return False
    except FileNotFoundError:
        pass
    return True


def _itself(folder):
    """The folder, where it is a link, so that it is told of."""
    folder = io_path(folder)
    return [folder] if os.path.lexists(folder) and _link(folder) else []


def _files(path):
    """Every file below, or the path itself; links, and folders that may not be read, as themselves."""
    if _link(path) or not path.is_dir():
        return [path]
    found = []

    def unread(error):
        if not isinstance(error, PermissionError):
            raise error
        found.append(Path(error.filename))
    for folder, folders, files in os.walk(path, onerror=unread):
        folder = Path(folder)
        if not all(_told(folder / name) for name in (folders or files)[:1]):
            found.append(folder)
            folders.clear()
            continue
        for name in list(folders):
            if _link(folder / name):
                folders.remove(name)
                files.append(name)
        found += [folder / name for name in files]
    return found


def installation(engine):
    """(engine folder, files folder, source) as the installation's own records say. Two of them must agree that it is here: one
    that was moved, or copied out of a backup, still names the place it came from."""
    engine = resolved(engine)
    try:
        machine = json.loads(io_path(engine / 'machine.json').read_text(encoding='utf-8'))
    except FileNotFoundError:
        raise NotOurs('not_installed') from None
    except ValueError:
        raise NotOurs('damaged') from None
    said = installed_files.recorded(engine)
    if said is None or not isinstance(machine, dict) or not machine.get('root') or resolved(machine['root']) != engine:
        raise NotOurs('elsewhere')
    return engine, Path(said['files']), Path(said['source'])


def catalogued():
    """{(name of a file, its bytes): the ends of the paths it is published under}, of every model FreeVideo fetches."""
    known = {}

    def walk(value):
        if isinstance(value, dict):
            name, size = value.get('file') or value.get('path') or value.get('name'), value.get('bytes') or value.get('size')
            if isinstance(name, str) and type(size) is int:
                known.setdefault((name.rsplit('/', 1)[-1], size), set()).add(name)
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
    for path in Path(__file__).resolve().parent.rglob('*.json'):
        if path.stat().st_size > 1000:
            try:
                walk(json.loads(path.read_text(encoding='utf-8')))
            except ValueError:
                continue
    return known


def _models(folder, known):
    """(ours, not ours) of a folder with models. A large file of a published name and size is that one, whatever its folder is
    called; a small one, such as a config.json, only where it is published."""
    ours, others = [], _itself(folder)
    names = {name for name, _ in known}
    for path in _files(folder) if io_path(folder).is_dir() and not _link(io_path(folder)) else ():
        below = path.relative_to(folder)
        size, text = path.lstat().st_size, below.as_posix()
        note = NOTES.fullmatch(path.name)['name']
        if (any(MADE.fullmatch(part) for part in below.parts[:-1]) or path.name in KNOWN_NOTES
                or MADE_IN.fullmatch(text) or FETCHED.fullmatch(text) or any(size > 2**20 or ('/' + text).endswith('/' + end) for end in known.get((path.name, size), ()))
                or note != path.name and note in names):
            ours.append(path)
        else:
            others.append(path)
    return ours, others


def _engine(engine, files, known):
    from . import accel_sets
    kinds = {**{name: SETTINGS for name in accel_sets.files()}, **{name: kind for kind, names in ENGINE.items() for name in names}}
    for path in _names(engine):
        name = path.name
        if name in MODELS:
            ours, others = _models(path, known)
            pictures = _pack(path / 'vdn/image_gen')
            ours, others = ours + [file for file in others if file in pictures], [file for file in others if file not in pictures]
            yield from ((PROGRAM, file) for file in ours)
            yield from ((None, file) for file in others)
            continue
        if name == installed_files.FOLDER and path == io_path(files):          # that of the freevideo command: listed on its own
            continue
        if name == 'downloads' and not _link(path):
            for entry in _names(path):
                yield from ((PROGRAM if DOWNLOADED.fullmatch(entry.name) else None, file) for file in _files(entry))
            continue
        if name == 'plugins' and not _link(path):
            for file in _files(path):
                yield PROGRAM if any(PACKAGES.fullmatch(part) for part in file.relative_to(path).parts[:2]) else SETTINGS, file
            continue
        base = BESIDE.fullmatch(name)
        kind = kinds.get(name) or base and kinds.get(base['name']) or (PROGRAM if LOCK.fullmatch(name) else SETTINGS if UNREAD.fullmatch(name) else None)
        yield from ((kind, file) for file in _files(path))


def _packages(engine, files):
    """Offline packages that were unpacked beside the engine, or, where the engine is in one of them, beside that one. Its models
    are other names of theirs, so that nothing is freed while they stay."""
    from . import package_layout
    owners = [engine.parent, *(pack.parent.parent for pack in engine.parents if package_layout.layout_name(pack.parent.name) in package_layout.CONTAINERS)]
    own = [io_path(engine), io_path(files)]
    for owner in owners:
        for name in package_layout.CONTAINERS:
            for pack in _names(owner / name):
                below = [file for file in _files(pack) if not any(one in file.parents for one in own)]
                ours = {pack} if pack.name == 'import.lock' else _packed(pack, below, engine)
                yield from ((PROGRAM if file in ours else None, file) for file in below)


def _packed(pack, below, engine):
    """Those of the files `below` a package that its own inventory names, at that size, and what importing it wrote. None of them where
    another installation lives in it, as an older offline one does with its works: it runs from these files. Nor where a folder of it
    may not be read, as that may be one."""
    from .package_layout import INNER, LEGACY_INNER, VERIFIED, layout_name, package_id, read_manifest
    if any(stat.S_ISDIR(path.lstat().st_mode) for path in below):
        return set()
    inner = next((pack / name for name in (INNER, LEGACY_INNER) if package_id(pack / name)), None)
    if inner is None:
        return set()
    try:
        receipt = json.loads((inner / VERIFIED).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        receipt = {}
    named = {name: row[0] for name, row in receipt.items() if isinstance(row, list) and row}      # what was imported: [bytes, ...]
    for marker in ('offline-package.json', 'runtime.json'):
        found = read_manifest(inner / marker)
        named.update({row['path']: row['bytes'] for row in found[1]['files']} if found else {})
    named, ours = {layout_name(name): size for name, size in named.items()}, set()
    for file in below:
        name = layout_name(file.relative_to(inner).as_posix()) if file.is_relative_to(inner) else None
        if name is None:
            continue
        compiled = re.fullmatch(r'(.*/)?__pycache__/([^/]+?)\.[a-z]+-\d+(?:\.opt-\d)?\.pyc', name)
        if (named.get(name) == file.lstat().st_size or name in map(layout_name, (VERIFIED, 'offline-package.json', 'runtime.json', NOTE))
                or name.startswith(VERIFIED + '.') and name.endswith('.tmp') or compiled and (compiled[1] or '') + compiled[2] + '.py' in named):
            ours.add(file)
        elif file.name in ('machine.json', installed_files.RECORD, 'freevideo-launcher.json') and not _of(file, engine):
            return set()
    return ours


def _of(record, engine):
    """Whether what an installation wrote about itself names this one."""
    try:
        said = json.loads(record.read_text(encoding='utf-8'))
        return resolved(said.get('engine_root') or said['root']) == engine
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def _works(files):
    from .private_store import PATTERNS
    for path in [*_itself(files / 'output'), *_names(files / 'output')]:
        names = dict(OUTPUT).get(path.name)
        if RECORDS.fullmatch(path.name):
            yield WORKS, path
        elif names is None or _link(path):
            yield from _left(files, path)
        else:
            for file in _files(path):
                below = file.relative_to(path).as_posix()
                kind = None if not names.fullmatch(below) else SETTINGS if path.name == 'FreeVideo' and below.startswith(TALKS + '/') else WORKS
                yield kind, file
    for path in [*_itself(files / 'input'), *_names(files / 'input')]:
        if not path.name.startswith('freevideo') or _link(path):
            yield from _left(files, path)
            continue
        for file in _files(path):
            below = file.relative_to(io_path(files / 'input')).as_posix()
            yield (WORKS if INPUT.fullmatch(below) or any(pattern.fullmatch(below) for _, pattern in PATTERNS) else None), file


def _left(files, path):
    """What a ComfyUI has of its own is not told about: it was never FreeVideo's to take away."""
    if files.name == installed_files.FOLDER:
        yield from ((None, file) for file in _files(path))


def _pack(folder):
    """The models of pictures and sound: those of which their own record says that FreeVideo downloaded them, as they were then."""
    from .image_gen import image_pack
    if not folder.is_dir() or _link(folder):
        return set()
    owned = image_pack._read(folder, image_pack.OWNERSHIP)
    ours = {folder / name for name, stamp in owned.items() if image_pack._owned_intact(folder / name, stamp)}
    if owned:
        ours |= {folder / name for name in (image_pack.OWNERSHIP, image_pack.LEDGER, 'pack.lock', *(notice for notice, _ in image_pack.NOTICES.values()))}
    return ours


def _image_models(files):
    place = io_path(files / 'models')
    folder = place / 'image_gen'
    ours = _pack(folder) if not _itself(place) else set()
    for path in [*_itself(place), *_names(place)]:
        for file in _files(path):
            if file in ours or path == folder and ours and file.relative_to(folder).parts[0] == 'logs':
                yield PROGRAM, file
            else:
                yield from _left(files, file)
    place = io_path(files / 'user')
    for path in [*_itself(place), *_names(place)]:
        for file in _files(path) if path.name == 'default' and not _link(path) else ():
            if CARRIED.fullmatch(file.relative_to(place).as_posix()):
                yield SETTINGS, file
            else:
                yield from _left(files, file)
        if path.name != 'default' or _link(path):
            yield from _left(files, path)


def shared_files(engine, files):
    """Whether another installation has its works in the same folder, which makes them its works too: '' when none has, 'another'
    when one does, 'unknown' when that cannot be made out: the launcher's settings, which name the two opened last, cannot be read,
    or the disk of the other one is not connected."""
    from . import disk_space, launcher_settings
    from .other_installations import opened
    try:
        for path in launcher_settings.model_directory_store().paths:
            there = [file for file in (io_path(path), io_path(path.with_suffix('.previous.json'))) if file.exists()]
            if not all(map(launcher_settings.read, there)):         # the newest may name one that the one before it does not
                return 'unknown'
    except (OSError, RuntimeError, ValueError):
        return 'unknown'
    for other in opened():
        try:
            if io_path(Path(other)).samefile(io_path(engine)):
                continue
            said = installed_files.recorded(other)
            if said and io_path(Path(said['files'])).samefile(io_path(files)):
                return 'another'
        except (FileNotFoundError, NotADirectoryError):
            if disk_space.away(Path(other)):
                return 'unknown'
        except OSError:
            return 'unknown'
    return ''


def listed(engine, files, *, shared=None, borrower=None):
    """(kind, file) of every file of this installation; the kind of one that is on no list is None."""
    known = catalogued()
    for kind, path in _engine(engine, files, known):
        if not (borrower and path.is_relative_to(io_path(engine / 'prepared'))):
            yield kind, path
    yield from _packages(engine, files)
    if not shared:
        yield from _works(files)
        yield from _image_models(files)


class Freed:
    """The bytes that deleting one file after the other frees: the last of its names is the one that does, so a file that has one
    outside the list frees nothing."""
    def __init__(self):
        self.seen = {}

    def by(self, info):
        if not stat.S_ISREG(info.st_mode) or info.st_nlink == 1:
            return info.st_size if stat.S_ISREG(info.st_mode) else 0
        key = info.st_dev, info.st_ino
        self.seen[key] = self.seen.get(key, 0) + 1
        return info.st_size if self.seen[key] == info.st_nlink else 0


def look(engine):
    """{engine, files, rows: {kind: {bytes, files}}, left: {bytes, files, names}, shared, lent}; bytes are those that become free.

    `left`: what is in the folders and on no list, or in one that may not be read; `names`: where, at most twenty. `shared`: 'another' installation has its works in
    the same folder, or that is 'unknown'; `lent`: another one reads this one's model. Neither is listed then: it stays."""
    engine, files, _ = installation(engine)
    shared, borrower = shared_files(engine, files), reader(engine)
    rows = {kind: dict(bytes=0, files=0) for kind in KINDS}
    left, names, freed = dict(bytes=0, files=0), [], Freed()
    for kind, path in listed(engine, files, shared=shared, borrower=borrower):
        info = path.lstat()
        if kind is None or stat.S_ISDIR(info.st_mode):
            left['files'] += 1
            left['bytes'] += info.st_size if stat.S_ISREG(info.st_mode) else 0
            if len(names) < 20:
                names.append(plain(path))
            continue
        row = rows[WORKS if kind == BOTH else kind]
        row['files'] += 1
        row['bytes'] += freed.by(info)
    return dict(engine=plain(engine), files=plain(files), rows=rows, left=dict(left, names=names), shared=shared, lent=bool(borrower))


def reader(engine):
    """Another installation that is set to use the model this one uses, where that lies in this one's own folder."""
    from .other_installations import lent
    try:
        folder = Path(json.loads(io_path(engine / 'machine.json').read_text(encoding='utf-8'))['cache'])
    except (FileNotFoundError, KeyError, TypeError):
        return None
    return lent(engine, folder) if resolved(folder).is_relative_to(engine) else None


def main(argv=None):
    from .paths import data_root
    parser = argparse.ArgumentParser(prog='freevideo uninstall', description='Show what uninstalling FreeVideo would delete')
    parser.add_argument('--dry-run', action='store_true', required=True, help='Only list it: nothing is deleted')
    parser.parse_args(argv)
    try:
        said = look(data_root())
    except NotOurs as error:
        print(json.dumps(dict(ok=False, reason=error.reason)))
        return 2
    print(json.dumps(dict(said, ok=True), ensure_ascii=False, indent=2))
    return 0
