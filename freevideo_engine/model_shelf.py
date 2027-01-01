"""What the models of an installation take on the disk, and deleting one: the same list for the launcher and for the page.

A row is one thing a person can name: a model, an acceleration, the prompt model. What several share counts for the one they
stand on, so the rows add up to the total. Deleting takes a whole thing or nothing: a folder is put aside under another name
first, so what stops in between leaves it installed or gone. Only what FreeVideo downloaded or made is ever offered; a file
that has another name somewhere else, as one that another installation uses, is not.

While a video is made nothing goes: the wish is written down (`model-shelf.json`) and carried out afterwards by whichever
process of FreeVideo is there. A level that was made with something deleted stays as it was saved; its videos are made as
recommended until that is downloaded again (accel_use.request).
"""
import copy
import errno
import json
import logging
import os
from pathlib import Path
import shutil
import stat
import threading
import time

from .long_paths import io_path

FILE, LOCK, ASIDE = 'model-shelf.json', 'model-shelf.lock', '.removing'
MODEL = 'MiniMax H3'                  # as its makers call it: what every video is made with
OWN = 'VDN'                           # what an installation makes it faster with unless something else is chosen
FAST_NAME = 'pi-H3'                   # the fast level's own model, as its makers call it
WHOLE = 'whole-'             # and the model: what the others stand on, where that is a row of its own
AGAIN = 3.              # seconds between two looks whether the video is over
FAST = 'sampler/pi-h3'   # the piece that the files of the fast level are
KEEP = 'keep'
DELETE = 'delete'
# What a refusal of the system means to the person who pressed the key.
REFUSED = dict(busy='busy_video', in_use='in_use', disk_away='away', disk_space='disk_space', lent='linked', elsewhere='linked', changed='changed', reused='reused')


class Refused(Exception):
    """It cannot be deleted now, or not at all: the page draws its new list."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class _Waits(Exception):
    """A video is being made, or waits to be."""


# --- sizes ---------------------------------------------------------------------------------------------------------------------
class _Seen:
    """Each file once, however many names it has in this installation."""

    def __init__(self):
        self.files, self.carried = set(), {}        # `carried`: {id of a LoRA's row: what goes with it}

    def size(self, *paths):
        """(bytes, those that deleting gives back) of files and whole folders; nothing behind a link is looked at."""
        total = gives = 0
        names = {}      # how many of a file's names lie in here: it goes with the last of them
        for info in (info for path in paths for info in _files(path)):
            file = (info.st_dev, info.st_ino)
            if info.st_ino and file in names:
                names[file] += 1
                gives += info.st_size if names[file] == info.st_nlink else 0
                continue
            if info.st_ino and file in self.files:
                continue
            self.files.add(file)
            names[file] = 1
            total += info.st_size
            gives += info.st_size if info.st_nlink == 1 else 0
        return total, gives


def _files(path):
    from .variant_cleanup import redirected
    path = io_path(path)
    try:
        info = os.lstat(path)
    except OSError:
        return
    if redirected(info):
        return
    if stat.S_ISREG(info.st_mode):
        yield info
        return
    for current, folders, files in os.walk(path):
        folders[:] = [name for name in folders if not redirected(os.lstat(os.path.join(current, name)))]
        for name in files:
            try:
                info = os.lstat(os.path.join(current, name))
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                yield info


# --- who uses it ---------------------------------------------------------------------------------------------------------------
def _levels(root):
    """([(label, stack)], pieces) of what a person can choose; no labels where there is no page to choose on or it cannot be read."""
    from . import accel_use
    pieces = accel_use._data({})['pieces']
    if not accel_use.shown():
        return [], pieces
    try:
        return _all_levels(root)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        logging.warning('[FreeVideo] Which levels use a model could not be read (%s).', type(error).__name__)
        return [], pieces


def _all_levels(root):
    """The same, with or without a page; raises what went wrong."""
    from . import accel_use, level_choices, levels
    from .accel_page import any_machine
    from .accel_sets import Sets
    sets = Sets(root)
    kept = sets.read()
    data = accel_use._data(kept)
    known = levels.Levels(sets, data, sets.remembered().get('machine') or any_machine(data), level_choices.choices(data))
    kept = levels.whole(kept)
    found = [(dict(id=name), made[0]) for name in levels.BUILT_IN if (made := known.built_in(kept, name))]
    return found + [(dict(name=row['name']), row['stack']) for row in kept['sets']], data['pieces']


def _in_use(root):
    """The stack that was in use before there were levels, where it is not saved as one: [] or [stack]."""
    from .accel_sets import Sets
    using = Sets(root).read()['using']
    return [using['stack']] if using else []


def bare(root, model):
    """Whether a level is made with this model and nothing that is downloaded for it: its own many steps, say. One with a piece
    that is here is known by that piece; one whose piece is not here can make no video now."""
    chosen, pieces = _all_levels(root)

    def of(stack):
        about = [pieces.get(entry.get('id')) or {} for entry in stack]
        return dict(model=model, name='base') in [each.get('package') for each in about] and not any(
            each.get('source') or (each.get('package') or dict(name='base')).get('name') != 'base' for each in about)
    return any(map(of, [*(stack for _, stack in chosen), *_in_use(root)]))


def _with(chosen, pieces, model, package=None):
    """The levels made with this model, or with this package of it."""
    def of(entry):
        about = (pieces.get(entry.get('id')) or {}).get('package') or {}
        return about.get('model') == model and package in (None, about.get('name'))
    return [label for label, stack in chosen if any(of(entry) for entry in stack)]


def _named(pieces, model, package):
    return next((piece.get('show', {}).get('name') for piece in pieces.values() if (piece.get('package') or {}) == dict(model=model, name=package)), None)


# --- the things there are --------------------------------------------------------------------------------------------------------
def _row(identity, kind, name, size, *, used=None, why=None, again=0, frees=None, **more):
    total, gives = size
    frees = gives if frees is None else frees
    if why is None and total and frees <= 0:
        why = 'linked'
    resets = [] if why else (used or {}).get('levels') or []         # their videos are made as recommended then
    return dict(dict(id=identity, kind=kind, name=name, bytes=total, frees=max(0, frees), used=used or {}, can=None if why else DELETE, why=why,
                     again=again, resets=resets, last=False, state='here', reason=None, short=0), **more)


def _videos(root, seen):
    """The installation's own video model, and what was installed beside it."""
    from . import beside_install
    from .beside_use import _usual
    from .chosen_model import is_own
    spec = beside_install.catalog()
    machine = json.loads(io_path(root / 'machine.json').read_text(encoding='utf-8'))
    chosen, pieces = _levels(root)
    rows, shared = [], 0
    # There is one model, which every video is made with, and what makes it faster. The installation's weight files hold the first of
    # these in them: `within` says so. A row's bytes are what goes when it is deleted: what the others are read through (tables and
    # one change) counts with the only one that is here, and with the model once there are two.
    for model, about in spec['models'].items():
        installed = beside_install.folders(root, model, spec=spec)
        if not installed:
            continue
        where = lambda package: beside_install.whole_folder(root, spec, model, package)
        packages = {package: str(where(package)) for package, what in about['packages'].items() if package != 'base' and not what.get('upgrade')}
        beside = [folder for each in installed if str(folder := Path(root) / 'prepared' / each) not in packages.values()]
        default = (spec.get('default') or {}).get('lora') if (spec.get('default') or {}).get('model') == model else None
        there = []
        for package, folder in packages.items():
            size = seen.size(folder)
            if not size[0]:
                continue
            there.append(_row('beside-%s-%s' % (model, package), 'piece', _named(pieces, model, package), size, used=dict(levels=_with(chosen, pieces, model, package)),
                              again=sum(each['bytes'] for each in about['packages'][package]['files']),
                              why='away' if beside_install.away(root, spec, model, package) else
                              'usual' if _usual(root) == model and package == default else
                              'linked' if beside_install.beside_places.of_another(root, Path(folder).parent) else None))
        size, again = seen.size(*beside), beside_install.again_bytes(root, spec, model)
        only = there[0] if len(there) == 1 and there[0]['can'] else None
        package = only['id'][len('beside-%s-' % model):] if only else None
        stands = beside_install.standing(root, model, lora=beside_install.only_lora(root), spec=spec)
        last = only and beside_install.last_of(root, model, package, spec=spec)     # a download of its own that stopped is no other one
        # Or the only one is a LoRA, whose row _loras makes: one that can be deleted there.
        files = {} if stands is None or not size[0] else {path: identity for path in stands.loras if (identity := _listed(root, path))}
        lora = next(iter(files)) if len(files) == 1 and stands.only(lora=next(iter(files))) else None
        own, alone = beside_install.has_own_weights(root, model, spec=spec), size[0] > 0 and stands is not None and not stands.packages and not stands.loras
        if last:                    # what it stands on goes with it
            only.update(frees=only['frees'] + size[1], again=only['again'] + again, last_of=model)
        elif lora:
            seen.carried[files[lora]] = dict(bytes=0 if own else size[0], frees=size[1], again=again, last_of=model)
        if own or alone:            # all of the model once more, as the installation's are others; or nothing that would take it along
            why = 'usual' if beside_install.needed(root, model, spec=spec) else None
            rows.append(_row(WHOLE + model, 'base', MODEL, size, again=again, why=why, alone=alone, used=dict(levels=_with(chosen, pieces, model)) if alone else
                             dict(pieces=[*(row['id'] for row in there), *files.values()]), resets=[] if why else _with(chosen, pieces, model)))
        elif last:
            only['bytes'] += size[0]
        elif not lora:
            shared += size[0]
        rows += there
    levels = [label for label, stack in chosen if not any((pieces.get(entry.get('id')) or {}).get('package') for entry in stack)]
    if not machine.get('cache'):
        return rows                 # no model of its own
    total, gives = seen.size(machine['cache'])
    rows.insert(0, _row('usual', 'usual', MODEL, (total + shared, gives), why='usual', used=dict(levels=[label for label, _ in chosen])))
    if not is_own(machine):
        rows.insert(1, _row('usual-own', 'piece', OWN, (0, 0), why='usual', within=True, used=dict(levels=levels)))
    return rows


def _packs(root, seen):
    """The other models, each with a folder of its own or files that its installer names."""
    from . import video_models
    from .image_gen import image_pack
    from .model_store import Store
    chosen, _ = _levels(root)
    lent = _models_lent(root)
    kept = Store(root, []).read().get('rows') or {}
    fast = [label for label, stack in chosen if any(entry.get('id') == FAST for entry in stack)]
    for identity, kind, provider, paths, _ in _kinds(root):
        try:
            size = seen.size(*(each for path in paths() for each in (path, _aside(path))))
            rows = [row for row in provider.rows() if identity in (row['id'], kind)]
            total, away = sum(row['bytes'] for row in rows), kind == 'part' and any(row.get('away') and not row['away']['missing'] for row in rows)
            if kind == 'image':
                total -= sum(row['bytes'] for row in image_pack.rows(group=provider._group(identity)) if row.get('shared'))
        except (OSError, ValueError):
            continue                            # a folder that cannot be read now
        if size[0] or away:             # on a disk that is not connected: it is there again with it
            yield _row(identity, kind, _picture_name(identity) if kind == 'image' else FAST_NAME if kind == 'fast' else provider.model['label'] if kind == 'part' else None, size, used=dict(images=True) if kind == 'image' else dict(levels=fast) if kind == 'fast' else {}, again=total,
                       why='away' if away else 'reused' if (kept.get(identity) or {}).get('reused') else 'linked' if (lent if kind != 'part' or provider.at_home() else provider.of_another()) else None,
                       # the one videos are made with now: they are made with the usual one after it is deleted
                       **(dict(now=video_models.chosen(root) == identity) if kind == 'part' else {}))


def _picture_name(identity):
    return {'image-qwen': 'Qwen-Image 2.1', 'image-moss': 'MOSS-Image'}.get(identity) or 'MiniMax H3 Image'


def _models_lent(root):
    """Whether another installation of this person reads its models from the same folder."""
    from . import other_installations
    from .comfy_bridge import engine_model_root
    of = lambda each: io_path(engine_model_root(environ=dict(os.environ, FREEVIDEO_HOME=str(each))))
    for other in other_installations.opened():
        try:
            if not io_path(Path(other)).samefile(io_path(root)) and of(other).samefile(of(root)):
                return True
        except (OSError, ValueError, KeyError, TypeError):
            continue            # gone, or not set up
    return False


def _kinds(root):
    """[(id, kind, provider, its paths, how it is deleted: 'folder' as a whole, 'files' by its own installer, or by its 'provider')]"""
    from . import fast_pack, model_providers as providers, subtitle_pack, swap_lora
    from .comfy_bridge import engine_model_root
    from .dubbing import pack
    from .image_gen import image_pack
    from .prompt_vlm import assets
    base = engine_model_root(environ=dict(os.environ, FREEVIDEO_HOME=str(root)))

    def files(group):
        # Not the text encoder, which videos are made with as well.
        return lambda: [image_pack.target(row, str(base)) for row in image_pack.rows(group=group) if not row.get('shared')]

    def swap():
        """Where it is downloaded to; another file of that name is a person's own."""
        folders = swap_lora.installation_folders(root)
        place = Path(folders.get_folder_paths('loras')[0]) if folders is not None else Path(base) / 'loras'
        return [path for row in swap_lora.catalog()['files'] if (path := place / row['target']).is_file() and path.stat().st_size == row['bytes']]
    fast = fast_pack.catalog()
    made = []
    try:
        from .video_models import folder
        # Everything of it on the disk, a download that was begun as well.
        made += [(one.model['id'], 'part', one, lambda one=one: [*one.folders(), folder(root, one.model)], 'provider') for one in providers.video_part_providers(base, root)]
    except Exception:                           # noqa: BLE001 - as below
        pass
    for identity, kind, make, paths, how in (
            ('prompt-vlm', 'prompt', providers.prompt_provider, lambda: [assets.directory(root)], 'folder'),
            ('dubbing-voice', 'voice', providers.dubbing_provider, lambda: [pack.base(root)], 'folder'),
            ('captions', 'captions', providers.subtitle_providers, lambda: [subtitle_pack.base(os.environ.get('FREEVIDEO_MODEL_ROOT') or Path(root) / 'models')], 'folder'),
            ('music-pack', 'music', providers.music_provider, files('music'), 'files'),
            ('swap-lora', 'swap', providers.swap_provider, swap, 'files'),
            ('fast-pack', 'fast', providers.fast_provider, lambda: [fast_pack._target(fast_pack.io_path(Path(base)), row) for row in fast_pack.rows(fast)] + [Path(root) / 'derived-cache' / 'fast-adapter'], 'files')):
        try:
            made.append((identity, kind, make(base, root), paths, how))
        except Exception:                       # noqa: BLE001 - as in default_providers: that kind is not in the table
            continue
    try:
        pictures = providers.image_provider(base, root)
        made += [(row['id'], 'image', pictures, files(pictures._group(row['id'])), 'files') for row in pictures.rows()]
    except Exception:                           # noqa: BLE001
        pass
    return made


def _loras(root, seen):
    """LoRAs in the installation's own folders, a person's own among them: deleted only by hand, and `again` where it is known
    where one came from."""
    from .lora_repo import Added
    chosen, pieces = _levels(root)
    added = {str(Path(row['file']) if Path(row['file']).is_absolute() else Path(row['folder']) / row['file']): row for row in Added(root).read().values() if row.get('file')}
    for place in _lora_places(root):
        for path in _lora_files(root, place):
            size = seen.size(path)
            if not size[0]:
                continue        # counted with what it belongs to
            name = path.relative_to(io_path(place)).as_posix()
            from_site = added.get(str(place / name))
            row = _row(_lora_id(place, name), 'lora', name.removesuffix('.safetensors'), size, again=size[0] if from_site else 0,
                       used=dict(levels=[label for label, stack in chosen if any(_is_file(entry.get('id'), pieces, from_site, path.name, size[0]) for entry in stack)]), place=str(place / name),
                       called=_called(pieces, from_site, path, size[0]))
            if more := seen.carried.get(row['id']):
                row.update(last_of=more['last_of'], **{key: row[key] + more[key] for key in ('bytes', 'frees', 'again')})
            yield row


def _lora_places(root):
    """The installation's own LoRA folders; none of another program, nor one of the person's own."""
    from .swap_lora import installation_folders
    folders = installation_folders(root)
    return [place for place in map(Path, folders.get_folder_paths('loras')) if io_path(place).resolve().is_relative_to(io_path(root).resolve())] if folders else []


def _lora_files(root, place):
    from .installation_cleanup import local_path
    return sorted(each for each in io_path(place).rglob('*.safetensors') if each.is_file() and local_path(root, each))       # nothing behind a link or a junction


def _listed(root, path):
    """The id of the row of this LoRA, where it has one with a key: '' for one that is not deleted here."""
    for place in _lora_places(root):
        for each in _lora_files(root, place):
            if os.path.samefile(each, io_path(path)) and each.stat().st_nlink == 1:
                return _lora_id(place, each.relative_to(io_path(place)).as_posix())
    return ''


def _called(pieces, from_site, path, size):
    """What a video's request may call this file."""
    from .accel_page import _lora
    found = {path.name, path.stem, *([from_site['id']] if from_site else [])}
    return sorted(found | {_lora(piece) for identity, piece in pieces.items() if (piece.get('source') or {}).get('sha256') and _is_file(identity, pieces, from_site, path.name, size)} - {''})


def _is_file(identity, pieces, from_site, name, size):
    """Whether a piece of a level is this file: added by a person, registered under its maker's name with what is in the file, or a
    file that was in a folder here already."""
    source = (pieces.get(identity) or {}).get('source') or {}
    if from_site is None:
        return 'host' not in source and 'url' not in source and (source.get('file'), source.get('bytes')) == (name, size)
    if identity == from_site['id']:
        return True
    from .accel_known import KNOWN
    whole = from_site['source']['sha256']
    return whole == source.get('sha256') or any({whole, source.get('sha256')} <= set(row['files']) for row in KNOWN)


def _lora_id(place, name):
    import hashlib
    return 'lora-file-' + hashlib.sha256(str(Path(place) / name).encode('utf-8', 'surrogatepass')).hexdigest()[:16]


PROGRAM_AGAIN = 600.    # seconds
_program = {}


def _needed(root, seen, left):
    """What every video needs whatever it is made with, and the program itself: nothing of it is deleted here, but it is said, so
    that the list adds up to what the installation takes."""
    parts = seen.size(root / 'models', root / 'prepared')[0] - left
    when, program = _program.get(str(root), (None, 0))
    if when is None or time.monotonic() - when > PROGRAM_AGAIN:         # tens of thousands of files, which only an update changes
        program = _Seen().size(*[root / name for name in ('envs', 'vendor', 'tools', 'python', 'wheels', 'compiler')])[0]
        _program[str(root)] = time.monotonic(), program
    for kind, size in (('parts', parts), ('program', program)):
        if size > 0:
            yield _row(kind, kind, None, (size, 0), why='needed')


def _earlier(root):
    """The weights of another precision that a later one took the place of. Only where the later one is in use: with the earlier
    one in use, the other is the one that was downloaded and waits for the switch."""
    from . import variant_cleanup
    from .model_upgrade import TARGET
    plan = variant_cleanup.scan(root)
    if plan['active'] != TARGET:
        return
    if plan['bytes'] and not plan['blockers']:
        yield _row('earlier', 'earlier', None, (plan['bytes'], plan['bytes']))
    for kept in plan['kept_variants'] if not plan['blockers'] else ():
        if kept['reason'] == 'fused-lora-variants':         # a person's LoRAs are in it: only by hand
            yield _row('earlier-' + kept['variant'], 'earlier', None, _Seen().size(kept['folder']), state='failed', reason='merged', place=kept['folder'])
    from .prepared_model import catalog
    known = catalog()
    for name in known['variants']:              # what is left of one that was being deleted
        folder = variant_cleanup.variant_folder(Path(root), known, name)
        if io_path(_aside(folder)).is_dir() and not io_path(folder).exists():
            yield _row('earlier-' + name, 'earlier', None, _Seen().size(_aside(folder)), state='failed', reason='merged', place=str(folder))


def _left(root):
    """What env_clean lists; no part of a download while a person holds one paused: it goes on from there."""
    from . import env_clean
    from .model_store import Store
    paused = any(row.get('state') == 'paused' for row in (Store(root, []).read(strict=True).get('rows') or {}).values())
    return [item for item in env_clean.leftovers(root) if not (paused and item.kind == 'partial')]


def _others(root):
    from . import disk_others
    left = {}
    for item in _left(root):
        kind = 'logs' if item.kind == 'setup_run' else 'unfinished'
        left[kind] = left.get(kind, 0) + item.bytes
    return [_row(kind, dict(unfinished='partial').get(kind, kind), None, (size, size)) for kind, size in left.items() if size] + [
        _row(left.id, left.kind, None, (left.bytes, 0 if left.why else left.bytes), why=left.why, again=left.again, place=left.place) for left in disk_others.found(root)]


# --- the list ------------------------------------------------------------------------------------------------------------------
def _read(root):
    if str(root) in _unsaved:
        return copy.deepcopy(_unsaved[str(root)])
    try:
        value = json.loads(io_path(Path(root) / FILE).read_text(encoding='utf-8'))
        value = value if isinstance(value, dict) else {}
        return dict(asked=dict(value.get('asked') or {}), done=value.get('done'), stays=dict(value.get('stays') or {}))
    except (OSError, ValueError, TypeError):
        return dict(asked={}, done=None, stays={})


_mutex, _unsaved = threading.RLock(), {}


def _write(root, change):
    from .locking import runtime_lock
    from .monitoring import save
    with _mutex:
        try:
            with runtime_lock(Path(root) / (FILE + '.lock'), inherit=False, wait_seconds=10):
                value = _read(root)
                change(value)
                save(Path(root) / FILE, value)
                _unsaved.pop(str(root), None)
        except OSError as error:
            if error.errno not in (errno.ENOSPC, errno.EDQUOT):
                raise
            value = _read(root)         # a full disk is what brings people here: this process remembers it until it can be written
            change(value)
            _unsaved[str(root)] = value
        return value


def _table(root):
    root, seen, rows = Path(root), _Seen(), []
    for part in (_videos, _packs, _loras):
        try:
            rows += part(root, seen)
        except (OSError, ValueError, KeyError, TypeError) as error:
            logging.warning('[FreeVideo] What the models take could not be read (%s: %s).', part.__name__, type(error).__name__)
    for part, to in ((_earlier, rows), (_others, None)):
        try:
            found = list(part(root))
        except Exception as error:              # noqa: BLE001 - the models are listed all the same
            logging.warning('[FreeVideo] What is left over could not be read (%s: %s).', part.__name__, type(error).__name__)
            found = []
        if to is None:
            others = found
        else:
            to += found
    try:
        rows += _needed(root, seen, sum(row['bytes'] for row in (*rows, *others) if row['id'] in ('decoder', 'sources', 'replaced') or row['kind'] == 'earlier'))
    except OSError as error:
        logging.warning('[FreeVideo] What every video needs could not be read (%s).', type(error).__name__)
    used = lambda row: not (row['used'].get('levels') or row['used'].get('pieces') or row['why'] in ('usual', 'needed'))
    # The model first, then what makes it faster, then the others.
    place = lambda row: 0 if row['id'] == 'usual' else 1 if row['id'] == 'usual-own' else 2 if row['kind'] == 'base' else 3 if row['kind'] in ('piece', 'fast') else 4
    return sorted(rows, key=lambda row: (place(row), used(row), -row['bytes'])), sorted(others, key=lambda row: -row['bytes'])


def view(root):
    """{total, free, rows, others, done}: see the interface note. A wish that nobody is carrying out is taken up again."""
    from . import disk_space
    root = Path(root)
    rows, others = _table(root)
    kept = _read(root)
    for row in rows:
        for name in ('called', 'last_of', 'alone'):
            row.pop(name, None)
    for row in (*rows, *others):
        said = kept['asked'].get(row['id'])
        if said and row['can']:
            row.update(state=said.get('state') or 'waiting', reason=said.get('reason'), short=said.get('short') or 0)
    # FreeVideo deletes the first by itself (startup_work): there is something to say only where it could not. The others go when a
    # person says so, and then wait where they can be seen.
    rows = [row for row in rows if row['id'] != 'earlier' or row['state'] == 'failed']
    go_on(root, kept)
    return dict(total=sum(row['bytes'] for row in rows), free=disk_space.free_bytes(root), rows=rows, others=others, done=kept['done'])


def act(root, identity, action):
    """`delete`, or `keep` for one that still waits; the list as it is now. Refused: it is not to be deleted (any more)."""
    root = Path(root)
    if action == KEEP:
        _write(root, lambda value: value['asked'].pop(identity, None) if (value['asked'].get(identity) or {}).get('state') != 'deleting' else None)
        return view(root)
    if action != DELETE:
        raise ValueError('Unknown action')
    rows, others = _table(root)
    row = next((row for row in (*rows, *others) if row['id'] == identity), None)
    if row is None or row['can'] != DELETE:
        raise Refused((row or {}).get('why') or 'gone')

    def wish(value):
        value['asked'][identity], value['done'] = dict(state='deleting', reason=None), None
    _write(root, wish)
    _wake(root)
    return view(root)


# --- deleting ------------------------------------------------------------------------------------------------------------------
_workers = {}


def go_on(root, kept=None):
    if any(said.get('state') in ('waiting', 'deleting') for said in (kept or _read(root))['asked'].values()):
        _wake(Path(root))


def tidy(root):
    """Weights that others took the place of go by themselves; those that could not be deleted are tried again at each start."""
    root = Path(root)
    if any(row['id'] == 'earlier' for row in _earlier(root)):
        _write(root, lambda value: value['asked'].update(earlier=dict(state='waiting', reason=None)))
        _wake(root)


def clean(root, identity):
    """One of the `others`, or `all` of them but files that may be a person's own."""
    root = Path(root)
    wanted = [row for row in _others(root) if row['can'] and (identity == row['id'] or identity == 'all' and row['id'] != 'replaced')]
    if not wanted and identity != 'all':
        raise Refused('gone')
    for row in wanted:
        act(root, row['id'], DELETE)
    return view(root)


def _wake(root):
    with _mutex:
        thread = _workers.get(str(root))
        if thread is None or not thread.is_alive():
            thread = _workers[str(root)] = threading.Thread(target=_work, args=(root,), name='freevideo-model-shelf', daemon=True)
            thread.start()
    return thread


def _work(root):
    """Carry out what is asked for, one after the other; only one process does."""
    from .locking import runtime_lock
    try:
        with runtime_lock(root / LOCK, inherit=False):
            while asked := [identity for identity, said in _read(root)['asked'].items() if said.get('state') in ('waiting', 'deleting')]:
                waits = 0
                for identity in asked:
                    waits += _one(root, identity)
                if waits == len(asked):
                    time.sleep(AGAIN)
    except BlockingIOError:
        pass                    # another process of this installation is at it
    except Exception:           # noqa: BLE001 - the wish stays written down, and the next look goes on
        logging.exception('[FreeVideo] Deleting a model stopped')


def _one(root, identity):
    """True where it has to wait."""
    def say(state, reason=None, short=0):
        def change(value):
            if identity in value['asked']:
                value['asked'][identity] = dict(state=state, reason=reason, short=short)
        _write(root, change)
    rows, others = _table(root)
    row = next((row for row in (*rows, *others) if row['id'] == identity), None)
    if row is None or row['can'] != DELETE:
        _write(root, lambda value: value['asked'].pop(identity, None))
        return False
    if identity not in _read(root)['asked']:
        return False            # kept after all
    before = sum(each['bytes'] for each in (*rows, *others) if each['why'] != 'needed')
    try:
        _delete(root, row)
    except _Waits:
        if _read(root)['asked'].get(identity, {}).get('state') != 'waiting':
            say('waiting')
        return True
    except Exception as error:  # noqa: BLE001 - said on its row, with a key to try again
        logging.warning('[FreeVideo] %s could not be deleted (%s).', identity, type(error).__name__)
        lacks = getattr(error, 'details', None) or {}
        say('failed', _reason(error), max(0, (lacks.get('needed_bytes') or 0) - (lacks.get('free_bytes') or 0)))
        return False
    left = sum(each['bytes'] for table in _table(root) for each in table if each['why'] != 'needed')
    try:                        # a quality level that waited for it does not have it fetched again
        from .model_providers import Beside
        from .model_store import Store
        Store(root, [Beside(root)]).deleted(Path(row['place']).stem if row['kind'] == 'lora' else identity)       # that file has its row's name
    except OSError as error:
        logging.warning('[FreeVideo] The download queue could not be told of a deleted model (%s).', type(error).__name__)
    if row['kind'] == 'part':
        _usual_again(root, identity)

    def done(value):
        value['asked'].pop(identity, None)
        value['done'] = dict(id=identity, kind=row['kind'], name=row['name'], bytes=max(0, before - left))
    _write(root, done)
    return False


def _usual_again(root, identity):
    """Videos are made with the usual model again where the one deleted was in use."""
    from . import chosen_video_model
    try:
        if chosen_video_model.current(root) == identity:
            chosen_video_model.choose(root, chosen_video_model.OWN)
    except OSError as error:
        logging.warning('[FreeVideo] The usual video model could not be chosen again (%s).', type(error).__name__)


def tidy_decoder(root, stand_aside=None):
    """The decoder as it was published goes by itself where the smaller one made of it is there whole (disk_others)."""
    from .disk_others import tidy_decoder as tidied
    root, before = Path(root), _read(root)['stays']
    after = tidied(root, before, stand_aside=stand_aside)
    if after != before:
        _write(root, lambda value: value.update(stays=after))


def _nothing_on(root, model, spec):
    from .beside_install import standing
    found = standing(root, model, spec=spec)
    return found is not None and not found.packages and not found.loras


def _reason(error):
    said = getattr(error, 'reason', None)
    if said in REFUSED:
        return REFUSED[said]
    code = getattr(error, 'errno', None)
    if code == errno.EROFS:
        return 'read_only'
    if isinstance(error, PermissionError):
        return 'in_use' if getattr(error, 'winerror', None) in (32, 33) else 'no_permission'
    return 'failed'


def _delete(root, row):
    from . import beside_install, disk_others, env_clean, swap_lora, variant_cleanup
    from .beside_use import asks_for, at_work
    from .locking import runtime_lock
    from .model_providers import Beside
    identity, kind = row['id'], row['kind']
    if kind in ('partial', 'logs'):
        wanted = [item for item in _left(root) if (item.kind == 'setup_run') == (kind == 'logs')]
        left = [result for result in env_clean.remove(root, wanted) if not result.removed and result.reason == 'in_use']
        if left:
            raise Refused('in_use')
        return
    beside = Beside(root)
    left = next((left for left in disk_others.found(root) if left.id == identity and left.why is None), None)
    if left is not None:
        if left.waits and not beside.let_go():
            raise _Waits
        try:
            left.clean()
        except (BlockingIOError, beside_install.Stopped) as error:
            raise _Waits from error             # an installation, or a video
        return

    def let_go():
        if not beside.let_go():
            raise _Waits
        return True
    for lock in ('setup.lock', 'launcher/host-setup.lock', 'beside-download.lock'):
        try:                    # an installation goes on: no engine lets go of anything for nothing
            with runtime_lock(root / lock, inherit=False):
                pass
        except BlockingIOError as error:
            raise _Waits from error
    spec = beside_install.catalog()
    model, package = next(((model, package) for model, about in spec['models'].items() for package in about['packages'] if identity == 'beside-%s-%s' % (model, package) or
                           (identity, package) == (WHOLE + model, 'base')), (None, None))

    def wanted():
        """By a video that waits its turn, or a long one between two of its parts."""
        if (which := model or row.get('last_of')) and at_work(root, which, spec=spec):
            return True
        if kind == 'part':          # a video may wait for one that is only half here: what there is of it goes all the same
            provider = next((provider for each, _, provider, *_ in _kinds(root) if each == identity), None)
            return provider is not None and any(one.get('ready') for one in provider.rows()) and asks_for(root, [identity])
        return model is None and kind in ('lora', 'fast', 'swap') and asks_for(root, dict(lora=row.get('called') or (), fast=['fast2'], swap=[swap_lora.catalog()['name']])[kind])
    if wanted():
        raise _Waits            # before an engine is asked for anything
    let_go()
    if wanted():
        raise _Waits
    try:
        if kind == 'earlier' and identity != 'earlier':
            with beside_install.no_video(root):
                _put_away(row['place'])
        elif kind == 'earlier':
            from .model_upgrade import TARGET
            variant_cleanup.clean(variant_cleanup.scan(root, expect_active=TARGET), receipt=root / 'logs' / ('retired-models-' + time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '.json'))
        elif kind == 'base':
            if row['alone']:
                beside_install.remove_model(root, model, spec=spec, let_go=let_go, unused=lambda: _nothing_on(root, model, spec))
            else:
                beside_install.remove_base(root, model, spec=spec, let_go=let_go)
        elif kind == 'piece':
            if row.get('last_of'):
                beside_install.remove_model(root, model, spec=spec, let_go=let_go, unused=lambda: beside_install.last_of(root, model, package, spec=spec))
            else:
                beside_install.remove(root, model, package, spec=spec, let_go=let_go)
        elif kind == 'lora':
            if base := row.get('last_of'):      # first: stopped in between, the file still has its row
                beside_install.remove_model(root, base, spec=spec, let_go=let_go, unused=lambda: beside_install.last_of(root, base, lora=row['place'], spec=spec))
            with beside_install.no_video(root):
                io_path(row['place']).unlink()
        else:
            _pack(root, identity)
    except (BlockingIOError, beside_install.Stopped) as error:
        # Of the engine's lock, or another change of the installation; a file a program holds is another matter.
        if isinstance(error, BlockingIOError) or error.reason == 'busy' or error.reason == 'in_use' and isinstance(error.__cause__, BlockingIOError):
            raise _Waits from error
        raise


def _pack(root, identity):
    from . import fast_pack, swap_lora
    from .beside_install import no_video
    from .network import hash_file
    provider, kind, paths, how = next((provider, kind, paths, how) for each, kind, provider, paths, how in _kinds(root) if each == identity)
    if how == 'files' and kind in ('image', 'music'):
        said = provider.remove(identity)        # takes the engine's lock itself, and keeps what a person put there
        if isinstance(said, dict) and (said['in_use'] or said['skipped'] and not said['removed']):
            raise Refused('in_use' if said['in_use'] else 'changed')
        return
    if how == 'provider':
        return provider.remove(identity)        # takes the engine's lock itself
    with no_video(root):
        if how == 'files':
            published = {(row['bytes'], row['sha256']) for row in (*fast_pack.rows(), *swap_lora.catalog()['files'])}
            for path in paths():
                if io_path(path).is_file():
                    if (io_path(path).stat().st_size, hash_file(io_path(path))) not in published:
                        raise Refused('changed')            # a person's own under that name
                    io_path(path).unlink()
                elif io_path(path).is_dir() or io_path(_aside(path)).is_dir():      # what was made of the file
                    _put_away(path)
            return
        for folder in map(Path, paths()):
            _put_away(folder)


def _put_away(folder):
    """Stopped or refused in between, what is left is still on the list (_aside), and the next time takes it."""
    folder, aside = Path(folder), _aside(folder)
    if io_path(aside).is_dir():
        shutil.rmtree(io_path(aside))
    if io_path(folder).is_dir():
        io_path(folder).rename(io_path(aside))      # first: Windows refuses it while a program has a file of it open
        shutil.rmtree(io_path(aside))


def _aside(path):
    path = Path(path)
    return path.with_name(path.name + ASIDE)
