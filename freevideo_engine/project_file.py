"""FreeVideo project files (.fvproj): a folder that carries a timeline, every shot's recipe and its media.

    <name>.fvproj/
      project.json            the project: name, timeline, shots (each names its recipe and its video)
      recipes/<shot>.json     how one shot was made: the request, the values the engine resolved, the model and
                              LoRA files by hash, the engine version and where it continued from
      media/<sha256>.<ext>    inputs and results, stored once by content hash
      receipts/               remote clearing receipts, kept as given

Reading never trusts the folder: every path must stay inside it, every media file must match its hash, and an
older format version is brought up to date in one place (migrate). Writing goes to a folder the user chose; a
project file holds prompts, so whoever exports it tells the user so (``contains_prompts``). Packing into one zip
file, opening and file association are a separate step (ext-5b), which calls ``read`` and ``verify``.

Only the standard library is used, so the lightweight client can read and write projects as well.
"""
import copy
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
import time
import zipfile
import zlib

PROJECT_FORMAT, RECIPE_FORMAT = 'freevideo-project', 'freevideo-recipe'
VERSION = 1
SUFFIX = '.fvproj'
PROJECT_FILE = 'project.json'
RECIPES, MEDIA, RECEIPTS = 'recipes', 'media', 'receipts'
MAX_JSON = 16 << 20
MAX_RECIPES = 256 << 20      # all of a project's recipes together: many thousands of ordinary ones
SHOT_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')
SHA256 = re.compile(r'[0-9a-f]{64}')
MEDIA_NAME = re.compile(r'media/([0-9a-f]{64})(\.[a-z0-9]{1,8})?')
CHUNK = 1 << 20


class ProjectError(ValueError):
    """``code``: not_a_project, unsupported_version, bad_project, bad_path, media_missing, media_changed."""
    def __init__(self, code, message, where=None):
        super().__init__(message if where is None else '%s (%s)' % (message, where))
        self.code, self.where = code, where


# ----- media ---------------------------------------------------------------------------------------------------

def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for chunk in iter(lambda: stream.read(CHUNK), b''):
            digest.update(chunk)
    return digest.hexdigest()


def add_media(folder, source):
    """Store ``source`` once under media/ by content hash; returns its project path ('media/<sha256>.<ext>').
    A hard link is used when the file is on the same disk, else a copy; the original is never moved or changed."""
    folder, source = Path(folder), Path(source)
    digest = file_sha256(source)
    ext = source.suffix.lower() if re.fullmatch(r'\.[a-z0-9]{1,8}', source.suffix.lower()) else ''
    relative = '%s/%s%s' % (MEDIA, digest, ext)
    target = folder / relative
    if not target.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name('.%s.tmp' % target.name)
        temporary.unlink(missing_ok=True)
        try:
            os.link(source, temporary)
        except OSError:
            shutil.copyfile(source, temporary)
        os.replace(temporary, target)
    return relative


def inside(folder, relative):
    """The file a project path names, refusing anything that leaves the folder."""
    if not isinstance(relative, str) or not relative or '\\' in relative or '\x00' in relative:
        raise ProjectError('bad_path', 'A project path is a relative path with / separators', relative)
    pure = PurePosixPath(relative)
    if not pure.parts or pure.is_absolute() or any(part in ('..', '') for part in pure.parts) or ':' in pure.parts[0]:
        raise ProjectError('bad_path', 'A project path stays inside the project folder', relative)
    folder = Path(folder).resolve()
    path = (folder / Path(*pure.parts)).resolve()
    if folder not in path.parents:
        raise ProjectError('bad_path', 'A project path stays inside the project folder', relative)
    return path


def check_media(folder, relative):
    """The media file at ``relative``, checked against the hash in its name."""
    match = MEDIA_NAME.fullmatch(relative or '')
    if not match:
        raise ProjectError('bad_path', 'Media is named media/<sha256>.<ext>', relative)
    path = inside(folder, relative)
    if not path.is_file():
        raise ProjectError('media_missing', 'A media file of the project is missing', relative)
    if file_sha256(path) != match.group(1):
        raise ProjectError('media_changed', 'A media file of the project was changed', relative)
    return path


# ----- JSON ----------------------------------------------------------------------------------------------------

def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(value, ensure_ascii=False, indent=1, sort_keys=True, allow_nan=False) + '\n'
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name, suffix='.tmp')
    with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def read_json(path):
    path = Path(path)
    try:
        if path.stat().st_size > MAX_JSON:
            raise ProjectError('bad_project', 'A project file is too large', path.name)
        value = json.loads(path.read_text('utf-8'), parse_constant=lambda name: None)
    except FileNotFoundError:
        raise ProjectError('not_a_project', 'This folder is not a FreeVideo project', path.name) from None
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise ProjectError('bad_project', 'A project file cannot be read: %s' % error, path.name) from None
    if not isinstance(value, dict):
        raise ProjectError('bad_project', 'A project file holds a JSON object', path.name)
    return value


def migrate(document, kind):
    """Bring a project or recipe document of any earlier version to the current one. Version 1 is the first."""
    expected = PROJECT_FORMAT if kind == 'project' else RECIPE_FORMAT
    if document.get('format') != expected:
        raise ProjectError('not_a_project', 'This is not a FreeVideo %s' % kind)
    version = document.get('v')
    if type(version) is not int or version < 1:
        raise ProjectError('bad_project', 'The %s names its version as "v"' % kind)
    if version > VERSION:
        raise ProjectError('unsupported_version', 'This FreeVideo reads %s files up to version %d; this one is %d. '
                           'Update FreeVideo to open it.' % (kind, VERSION, version))
    return document


# ----- recipes -------------------------------------------------------------------------------------------------

# What decides whether a run repeats bit for bit, besides the files: the GPU model and the software under it. No
# serial number or UUID is kept, so a shared project does not identify the machine it was made on.
MACHINE = ('gpu_name', 'capability', 'driver_version', 'cuda_version', 'torch_version')
RESOLVED = ('seed', 'width', 'height', 'frames', 'fps', 'seconds', 'quality', 'two_pass', 'base_steps', 'refine_steps',
            'preview', 'sampler', 'attention', 'precision', 'step_cache', 'upscale_factor', 'fast_mode', 'hide_tail',
            'continuation_source')
# Where a recipe's request comes from: the request the work was submitted with; what its run recorded (the request
# is put together again, and may leave out what a request has no field for); or the graph an older video keeps.
SOURCES = ('request', 'record', 'converted')


def recipe(request, *, resolved=None, models=(), loras=(), engine=None, inputs=(), output=None, continue_from=None,
           work=None, created_at=None, machine=None, source=None, run=None, notes=(), parts=None):
    """A recipe document. ``request`` is a task request document ({'v': 1, 'kind': 'video', 'params': {...}}),
    so a recipe can be submitted again unchanged. ``models`` and ``loras`` are [{'name', 'size', 'sha256', ...}];
    ``inputs`` are [{'role', 'media'}] and ``output`` is {'media'} with media/ paths of the same project.

    ``source`` (SOURCES) says where the request comes from; ``run`` is what the engine was started with, without
    file locations ([[option, value or true]]); ``notes`` say what the request does not carry; ``parts`` are the
    saved works a video made in several parts was joined from. All four are left out when not given."""
    if not isinstance(request, dict) or request.get('v') != 1 or not isinstance(request.get('params'), dict):
        raise ProjectError('bad_project', 'A recipe holds a task request document {"v": 1, "kind", "params"}')
    if source is not None and source not in SOURCES:
        raise ProjectError('bad_project', 'A recipe comes from one of: %s' % ', '.join(SOURCES))
    document = dict(format=RECIPE_FORMAT, v=VERSION, request=copy.deepcopy(request),
                    resolved={key: value for key, value in (resolved or {}).items() if key in RESOLVED},
                    models=[dict(row) for row in models], loras=[dict(row) for row in loras],
                    engine=dict(engine or {}), inputs=[dict(row) for row in inputs],
                    output=dict(output) if output else None, continue_from=copy.deepcopy(continue_from),
                    work=work, created_at=created_at,
                    machine={key: (machine or {}).get(key) for key in MACHINE} if machine else None)
    if source is not None:
        document['source'] = source
    if run is not None:
        document['run'] = [list(pair) for pair in run]
    if notes:
        document['notes'] = copy.deepcopy(list(notes))
    if parts:
        document['parts'] = list(parts)
    return document


def check_recipe(place, document, where):
    migrate(document, 'recipe')
    request = document.get('request')
    if not isinstance(request, dict) or not isinstance(request.get('params'), dict):
        raise ProjectError('bad_project', 'A recipe holds its request', where)
    for key in ('models', 'loras', 'inputs'):
        rows = document.get(key)
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ProjectError('bad_project', '%s is a list of objects' % key, where)
    for key in ('resolved', 'engine', 'machine', 'output'):
        if document.get(key) is not None and not isinstance(document[key], dict):
            raise ProjectError('bad_project', '%s is an object' % key, where)
    for row in document['models'] + document['loras']:
        if row.get('name') is not None and not isinstance(row['name'], str):
            raise ProjectError('bad_project', 'A model has a name', where)
        if row.get('sha256') is not None and not SHA256.fullmatch(str(row['sha256'])) or \
                row.get('git_blob') is not None and not re.fullmatch(r'[0-9a-f]{40}', str(row['git_blob'])):
            raise ProjectError('bad_project', 'A model hash is 64 hex digits', where)
    for row in document['inputs'] + ([document['output']] if document.get('output') else []):
        place.check_media(row.get('media'))
    return document


# ----- projects ------------------------------------------------------------------------------------------------

def has_prompt(request):
    params = (request or {}).get('params') or {}
    return any(isinstance(params.get(key), str) and params[key].strip()
               for key in ('prompt', 'negative_prompt')) or bool(params.get('part_prompts'))


def write(folder, *, name, shots, timeline=None, receipts=(), created_at=None, app=None):
    """Write a project into ``folder`` (created; an existing project there is replaced file by file).

    shots: [{'id', 'label'?, 'recipe': recipe document, 'media': {project path: source file}}]; every media path a
    recipe names must be in ``media`` (or already in the folder). timeline: the editor's project document, with
    clips naming media/ paths. Returns {'path', 'shots', 'media_bytes', 'contains_prompts'}."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    rows, seen, prompts = [], set(), False
    for shot in shots:
        identity = shot.get('id')
        if not isinstance(identity, str) or not SHOT_ID.fullmatch(identity) or identity in seen:
            raise ProjectError('bad_project', 'Each shot has its own id (letters, digits, _ and -)', identity)
        seen.add(identity)
        document = shot['recipe']
        for relative, source in (shot.get('media') or {}).items():
            stored = add_media(folder, source)
            if stored.split('.')[0] != relative.split('.')[0]:
                raise ProjectError('media_changed', 'A media file does not match the hash it is named by', relative)
        relative = '%s/%s.json' % (RECIPES, identity)
        check_recipe(Folder(folder), document, relative)
        write_json(inside(folder, relative), document)
        prompts = prompts or has_prompt(document['request'])
        rows.append(dict(id=identity, label=shot.get('label'), recipe=relative,
                         video=(document.get('output') or {}).get('media')))
    for receipt in receipts:
        write_json(folder / RECEIPTS / ('%s.json' % hashlib.sha256(json.dumps(receipt, sort_keys=True).encode()).hexdigest()[:16]),
                   receipt)
    project = dict(format=PROJECT_FORMAT, v=VERSION, name=str(name)[:200], created_at=created_at, app=dict(app or {}),
                   shots=rows, timeline=copy.deepcopy(timeline), contains_prompts=prompts)
    if timeline is not None:
        for relative in timeline_media(timeline):
            check_media(folder, relative)
    write_json(folder / PROJECT_FILE, project)
    media_bytes = sum(path.stat().st_size for path in (folder / MEDIA).glob('*') if path.is_file())
    return dict(path=str(folder), shots=len(rows), media_bytes=media_bytes, contains_prompts=prompts)


def timeline_media(value):
    """Every media path a timeline names: the "path" of each {"kind": "media"} source, at any depth. Other text
    (a title clip that happens to read "media/...") is not a file reference."""
    found = []
    if isinstance(value, dict):
        if value.get('kind') == 'media' and 'path' in value:
            found.append(value['path'])
        for key, child in value.items():
            if isinstance(child, (dict, list)):
                found += timeline_media(child)
    elif isinstance(value, list):
        for child in value:
            found += timeline_media(child)
    return found


class Folder:
    """A project folder on disk."""
    def __init__(self, path):
        self.path = Path(path)

    def size(self, relative):
        try:
            return inside(self.path, relative).stat().st_size
        except OSError:
            return 0        # json() says what is wrong with it

    def json(self, relative):
        return read_json(inside(self.path, relative))

    def check_media(self, relative):
        if not isinstance(relative, str):
            raise ProjectError('bad_path', 'Media is named media/<sha256>.<ext>')
        check_media(self.path, relative)

    def close(self):
        pass


ENTRY = re.compile(r'project\.json|recipes/[A-Za-z0-9][A-Za-z0-9_-]{0,63}\.json|media/[0-9a-f]{64}(\.[a-z0-9]{1,8})?'
                   r'|receipts/[0-9a-f]{16}\.json')
MAX_ENTRIES = 20000
MAX_RATIO = 200          # a JSON entry may shrink this much when compressed, no more
# What a damaged or unexpected archive raises while an entry is read; all of it means "not a usable project".
DAMAGED = (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError, ValueError)


class Packed:
    """A packed project (one zip file), read in place without extracting. Only the entry names the format
    allows are accepted; links, folders outside the layout and repeated names are refused."""
    def __init__(self, path):
        try:
            self.zip = zipfile.ZipFile(path)
        except (OSError, zipfile.BadZipFile) as error:
            raise ProjectError('not_a_project', 'This file is not a FreeVideo project: %s' % error) from None
        infos = self.zip.infolist()
        if len(infos) > MAX_ENTRIES:
            self.zip.close()
            raise ProjectError('bad_project', 'The project file has too many entries')
        self.entries, folded = {}, set()
        for info in infos:
            name = info.filename
            if info.is_dir():
                continue
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode) or not ENTRY.fullmatch(name) or name in self.entries or name.lower() in folded:
                # Names that differ only in case would overwrite each other on Windows and macOS disks.
                self.zip.close()
                raise ProjectError('bad_path', 'The project file has an entry outside its layout', name)
            if info.flag_bits & 0x1 or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                self.zip.close()
                raise ProjectError('bad_project', 'The project file has an encrypted or unsupported entry', name)
            folded.add(name.lower())
            if info.compress_type != zipfile.ZIP_STORED and info.file_size > MAX_RATIO * max(info.compress_size, 1):
                self.zip.close()
                raise ProjectError('bad_project', 'An entry of the project file expands too much', name)
            self.entries[name] = info

    def _open(self, relative, limit=None):
        info = self.entries.get(relative)
        if info is None:
            raise ProjectError('media_missing' if relative.startswith('media/') else 'not_a_project',
                               'A file of the project is missing', relative)
        if limit is not None and info.file_size > limit:
            raise ProjectError('bad_project', 'A project file is too large', relative)
        return self.zip.open(info)

    def size(self, relative):
        info = self.entries.get(relative)
        return info.file_size if info is not None else 0

    def json(self, relative):
        try:
            with self._open(relative, MAX_JSON) as stream:
                data = stream.read(MAX_JSON + 1)
        except ProjectError:
            raise
        except DAMAGED as error:
            raise ProjectError('bad_project', 'The project file is damaged: %s' % error, relative) from None
        if len(data) > MAX_JSON:
            raise ProjectError('bad_project', 'A project file is too large', relative)
        try:
            value = json.loads(data.decode('utf-8'), parse_constant=lambda name: None)
        except (UnicodeDecodeError, ValueError) as error:
            raise ProjectError('bad_project', 'A project file cannot be read: %s' % error, relative) from None
        if not isinstance(value, dict):
            raise ProjectError('bad_project', 'A project file holds a JSON object', relative)
        return value

    def check_media(self, relative):
        match = MEDIA_NAME.fullmatch(relative) if isinstance(relative, str) else None
        if not match:
            raise ProjectError('bad_path', 'Media is named media/<sha256>.<ext>', relative)
        digest = hashlib.sha256()
        try:
            with self._open(relative) as stream:
                for chunk in iter(lambda: stream.read(CHUNK), b''):
                    digest.update(chunk)
        except ProjectError:
            raise
        except DAMAGED as error:
            raise ProjectError('bad_project', 'The project file is damaged: %s' % error, relative) from None
        if digest.hexdigest() != match.group(1):
            raise ProjectError('media_changed', 'A media file of the project was changed', relative)

    def close(self):
        self.zip.close()


class Once:
    """A place whose files are each read and checked once, however many shots name them."""
    def __init__(self, place):
        self.place, self.documents, self.checked, self.left = place, {}, set(), MAX_RECIPES

    def recipe(self, relative, check):
        if relative not in self.documents:
            self.left -= self.place.size(relative)
            if self.left < 0:
                raise ProjectError('bad_project', 'The recipes of the project are too large', relative)
            document = self.place.json(relative)
            check(document)
            self.documents[relative] = document
        return self.documents[relative]

    def check_media(self, relative):
        if not isinstance(relative, str) or relative not in self.checked:
            self.place.check_media(relative)
            self.checked.add(relative)


def open_place(path):
    path = Path(path)
    if path.is_dir():
        return Folder(path)
    if path.is_file():
        return Packed(path)
    raise ProjectError('not_a_project', 'There is no FreeVideo project at this path', str(path))


def read(path, *, check_hashes=True):
    """The project at ``path`` (a project folder or a packed .fvproj file) with its recipes loaded:
    {'project', 'recipes': {shot id: recipe}}. Raises ProjectError on anything that does not hold together."""
    place = open_place(path)
    once = Once(place)
    try:
        project = migrate(place.json(PROJECT_FILE), 'project')
        shots = project.get('shots')
        if not isinstance(shots, list):
            raise ProjectError('bad_project', 'shots is a list', PROJECT_FILE)
        recipes = {}
        for row in shots:
            if not isinstance(row, dict) or not SHOT_ID.fullmatch(str(row.get('id'))) or row['id'] in recipes:
                raise ProjectError('bad_project', 'Each shot has its own id', PROJECT_FILE)
            if not isinstance(row.get('recipe'), str):
                raise ProjectError('bad_path', 'A shot names its recipe', PROJECT_FILE)
            inside(Path('/project'), row['recipe'])          # the same path rules for a folder and a packed file
            recipes[row['id']] = once.recipe(row['recipe'], lambda document: check_recipe(once, document, row['recipe'])
                                             if check_hashes else migrate(document, 'recipe'))
        if check_hashes and project.get('timeline') is not None:
            for relative in timeline_media(project['timeline']):
                once.check_media(relative)
        return dict(project=project, recipes=recipes)
    finally:
        place.close()


# ----- pack and unpack ----------------------------------------------------------------------------------------

STORED_SUFFIXES = ('.mp4', '.mov', '.webm', '.png', '.jpg', '.jpeg', '.webp', '.m4a', '.mp3', '.ogg', '.opus')
FIXED_TIME = (1980, 1, 1, 0, 0, 0)


def pack(folder, target):
    """One .fvproj file from a project folder (checked first). Media is stored as is, JSON compressed; entries in
    a fixed order with a fixed time, so the same project packs to the same bytes. Returns the file size."""
    folder, target = Path(folder), Path(target)
    loaded = read(folder)
    # Only what read() checked, and never a link: a link in the folder could point at any file of this computer.
    recipes = {row['recipe'] for row in loaded['project']['shots']}
    names = [PROJECT_FILE] + sorted(
        path.relative_to(folder).as_posix() for sub in (RECIPES, MEDIA, RECEIPTS) if (folder / sub).is_dir()
        and not (folder / sub).is_symlink()
        for path in (folder / sub).iterdir() if path.is_file() and not path.is_symlink() and not path.name.startswith('.')
        and (sub != RECIPES or path.relative_to(folder).as_posix() in recipes))
    if (folder / PROJECT_FILE).is_symlink() or any(inside(folder, name).is_symlink() for name in recipes):
        raise ProjectError('bad_path', 'A project file is a link', PROJECT_FILE)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=target.parent, prefix='.' + target.name, suffix='.tmp')
    os.close(descriptor)
    try:
        with zipfile.ZipFile(temporary, 'w', allowZip64=True) as archive:
            for name in names:
                if not ENTRY.fullmatch(name):
                    continue
                info = zipfile.ZipInfo(name, FIXED_TIME)
                info.external_attr = 0o644 << 16
                info.compress_type = zipfile.ZIP_STORED if name.endswith(STORED_SUFFIXES) else zipfile.ZIP_DEFLATED
                with open(folder / name, 'rb') as source, archive.open(info, 'w', force_zip64=True) as out:
                    shutil.copyfileobj(source, out, CHUNK)
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return target.stat().st_size


def unpack(source, target, *, free_bytes=None):
    """A project folder at ``target`` (which must not exist yet) from a packed .fvproj. Everything is checked
    before the folder appears: the layout, the sizes against the free space, every hash. Returns read()'s value."""
    source, target = Path(source), Path(target)
    if target.exists():
        raise ProjectError('bad_path', 'Choose a folder that does not exist yet', str(target))
    packed = Packed(source)
    try:
        total = sum(info.file_size for info in packed.entries.values())
        target.parent.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(target.parent).free if free_bytes is None else free_bytes
        if total > free:
            raise ProjectError('bad_project', 'The project needs %.1f GB and the disk has %.1f GB free'
                               % (total / 1e9, free / 1e9))
        work = Path(tempfile.mkdtemp(dir=target.parent, prefix='.' + target.name + '.'))
        try:
            for name, info in packed.entries.items():
                path = inside(work, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                written = 0
                try:
                    with packed.zip.open(info) as stream, open(path, 'xb') as out:
                        for chunk in iter(lambda: stream.read(CHUNK), b''):
                            written += len(chunk)
                            if written > info.file_size:      # never trust the size the header claims
                                raise ProjectError('bad_project', 'An entry is longer than it says', name)
                            out.write(chunk)
                except ProjectError:
                    raise
                except DAMAGED as error:
                    raise ProjectError('bad_project', 'The project file is damaged: %s' % error, name) from None
                except FileExistsError:
                    raise ProjectError('bad_path', 'Two entries of the project file name the same file', name) from None
            value = read(work)
            os.replace(work, target)
            return value
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise
    finally:
        packed.close()


# ----- verify --------------------------------------------------------------------------------------------------

def verify(document, *, models_now, loras_now=(), engine_now=None, machine_now=None):
    """Whether this machine can make the shot again bit for bit. Bit-identical results are promised only for the
    same machine and the same request; this reports what differs so the page can say "the result will differ".

    models_now / loras_now: [{'name', 'sha256'}] of the files this installation would use; engine_now: {'version'};
    machine_now: {MACHINE keys} of this computer (a recipe without a machine record cannot promise the same result).
    Returns {'same': bool, 'differences': [{'what', 'name', 'recipe', 'now'}]}."""
    differences = []

    def identity(row):
        return row.get('sha256') or (('git:' + row['git_blob']) if row.get('git_blob') else None)

    def compare(what, before, now):
        current = {row.get('name'): identity(row) for row in now}
        for row in before:
            name, digest = row.get('name'), identity(row)
            if digest is None or current.get(name) != digest:  # an unknown hash cannot promise the same result
                differences.append(dict(what=what, name=name, recipe=digest, now=current.get(name)))
    compare('model', document.get('models') or [], models_now)
    compare('lora', document.get('loras') or [], loras_now)
    before = (document.get('engine') or {}).get('version')
    now = (engine_now or {}).get('version')
    if before != now:
        differences.append(dict(what='engine', name='FreeVideo', recipe=before, now=now))
    if machine_now is not None:
        recorded = document.get('machine') or {}
        for key in MACHINE:
            if recorded.get(key) is None or recorded.get(key) != machine_now.get(key):
                differences.append(dict(what='machine', name=key, recipe=recorded.get(key), now=machine_now.get(key)))
    return dict(same=not differences, differences=differences)
