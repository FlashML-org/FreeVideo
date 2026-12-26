"""Reads and checks the files beside this one. Standard library only: no torch, no network, nothing about this machine.

The fields
----------
specs/<model>.json: schema, id, kind, license, run.adapter, groups, stages, slots, compute, original.
    groups.<name>.files.<precision>: where the program lists those files, [{catalog, group | variant | repo, under}].
    A slot: id, name, required (one piece must stand there), many (several may), fallback (piece ids tried in order when a
    required slot is left empty), by ([{name, ready}]: what a piece may be limited to; ready false = kept for later),
    params (every piece in the slot has these).
    compute: the first row whose `when` matches names what the arithmetic runs in (not chosen by anyone).
    original: the pieces of the model as published, one per slot it fills, each with its default params.
pieces/<slot>-<name>.json:
    id, code (1-127, for share codes; never changed or used again), version, slots (where it may stand; put in one of them
    at a time), layer, bind (the least a change of it rebuilds), picture, saves, show {name, line: {words: key} or {en: text}}.
    params {name: {type: int|number|bool|choice, min, max, step, choices, default, ui_min, ui_max, ready}}; ready false means
    a choice is kept and said to be not done yet, never applied.
    needs / excludes: ONLY what the engine refuses, each with source {file, says}. needs [{slot, one_of | params}],
    excludes [{slot}].  rules: the engine's limits between a piece's own params.
    where {name of the slot's by: values}: where it works.
    idle [{steps_below}]: when it does nothing; it stays and says so (no_effect).
    needs_machine {vendor, arch, installed}, installed_not_offered (true: setup does not offer it),
    needs_kernel, kernel_not_shipped (true: no installation brings that kernel by
    itself, so the piece is offered only where it was found), fits {model}, state ('planned'), fixed (cannot be taken off,
    and why), download (the kind of its own row in the download queue, for one that does not come with the model's files),
    package {model, name} (the same for one that beside_models.json lists: its files, sizes and hashes stand there alone; until
    they are published the piece is as good as planned), faster, overlaps, value.
    A piece a person added: id user/<first 12 of the file's sha256>, no code, and source {host: huggingface|modelscope,
    repo, revision, file, bytes, sha256, license} or {url, bytes, sha256, license}; license {name, url, base};
    made_from {sha256, converter} in source for a file converted here; target video|image; checked {at, engine, result},
    the trial run, which another engine version owes again. The shipped ones use the model's own files and have none of these.
    No multipliers and no memory numbers: those belong to measured whole stacks.
recommended.json: rows of {when {model, tier, ...machine}, stack {slot: [ids, the first usable is taken]},
    params {piece id: {name: value}}, evidence, since}; in a slot with `many` every id is put on."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCHEMA = 1
LAYERS = ('steps', 'pass', 'block', 'op', 'weights', 'transfer')
BINDS = ('none', 'rebind', 'weights', 'engine', 'process')
PICTURES = ('same', 'last-bits', 'changes')
SAVES = ('steps', 'blocks', 'speed', 'transfer')
MACHINE = ('vendor', 'arch', 'installed')
CODES = range(1, 128)
TYPES = ('int', 'number', 'bool', 'choice')
SPEC = ({'schema', 'id', 'kind', 'license', 'run', 'groups', 'stages', 'slots', 'compute', 'original'}, set())
SLOT = ({'id', 'name', 'required', 'many', 'fallback', 'by', 'params'}, set())
PIECE = ({'id', 'version', 'slots', 'layer', 'bind', 'picture', 'saves', 'show'},
         {'value', 'where', 'params', 'rules', 'needs', 'excludes', 'suits', 'idle', 'needs_machine', 'needs_kernel', 'kernel_not_shipped', 'installed_not_offered', 'fits', 'state',
          'faster', 'overlaps', 'download', 'package', 'source', 'target', 'checked', 'code'})
ROW = ({'when', 'stack', 'params', 'evidence', 'since'}, set())
PARAM = ({'type', 'default', 'ready'}, {'min', 'max', 'step', 'choices', 'ui_min', 'ui_max'})
SOURCE = ({'bytes', 'sha256', 'license'}, {'host', 'repo', 'revision', 'file', 'url', 'made_from'})
# A file the person already had in a folder of this computer: nobody published it to us, so there is no address and no
# licence to show. It never goes into a share code.
LOCAL_SOURCE = ({'file', 'bytes', 'sha256'}, set())
LICENSE = ({'name', 'url', 'base'}, set())
MADE_FROM = ({'sha256', 'converter'}, set())
CHECKED = ({'at', 'engine', 'result'}, set())
HOSTS = ('huggingface', 'modelscope')
TARGETS = ('video', 'image')
USER = 'user/'


class Invalid(ValueError):
    def __init__(self, problems):
        super().__init__('; '.join(problems))
        self.problems = problems


def _fields(value, shape, where, problems):
    required, optional = shape
    if not isinstance(value, dict):
        problems.append('%s: not an object' % where)
        return False
    problems.extend('%s: missing %s' % (where, name) for name in sorted(required - set(value)))
    problems.extend('%s: unknown field %s' % (where, name) for name in sorted(set(value) - required - optional))
    return required <= set(value)


def fits(definition, value):
    """Whether a value is one a param definition allows."""
    kind = definition['type']
    if kind == 'bool':
        return type(value) is bool
    if kind == 'choice':
        return type(value) is not bool and value in definition['choices']
    if type(value) is bool or not isinstance(value, int if kind == 'int' else (int, float)):
        return False
    return definition['min'] <= value <= definition['max']


def check_params(params, where, problems):
    for name, said in params.items():
        label = '%s param %s' % (where, name)
        if not _fields(said, PARAM, label, problems):
            continue
        if said['type'] not in TYPES:
            problems.append('%s: unknown type %r' % (label, said['type']))
        elif said['type'] in ('int', 'number') and not {'min', 'max'} <= set(said):
            problems.append('%s: needs min and max' % label)
        elif not fits(said, said['default']):
            problems.append('%s: the default is out of range' % label)


def check_piece(piece, where, problems):
    """One piece by itself, shipped or added by a person."""
    if not _fields(piece, PIECE, where, problems):
        return False
    for name, allowed in (('layer', LAYERS), ('bind', BINDS), ('picture', PICTURES), ('state', ('planned',))):
        if name in piece and piece[name] not in allowed:
            problems.append('%s: unknown %s %r' % (piece['id'], name, piece[name]))
    added = str(piece['id']).startswith(USER)
    if added:
        if 'code' in piece:
            problems.append('%s: an added piece has no code' % piece['id'])
    elif type(piece.get('code')) is not int or piece['code'] not in CODES:
        problems.append('%s: the code is 1 to 127' % piece['id'])
    problems.extend('%s: unknown saves %r' % (piece['id'], s) for s in piece['saves'] if s not in SAVES)
    problems.extend('%s: unknown machine field %s' % (piece['id'], k) for k in piece.get('needs_machine', {}) if k not in MACHINE)
    check_params(piece.get('params', {}), piece['id'], problems)
    for key in ('needs', 'excludes'):
        for rule in piece.get(key, []):
            if set(rule.get('source', {})) != {'file', 'says'}:
                problems.append('%s: every %s names where the engine refuses it' % (piece['id'], key))
    if 'package' in piece:
        package = piece['package']
        if added or 'download' in piece or not isinstance(package, dict) or set(package) != {'model', 'name'} \
                or not all(isinstance(value, str) and re.fullmatch('[a-z0-9][a-z0-9.-]*', value) for value in package.values()):
            problems.append('%s package: the model and the name of a package of beside_models.json, on a shipped piece without a download' % piece['id'])
    source = piece.get('source')
    if added and source is None:
        problems.append('%s: an added piece says where its file is from' % piece['id'])
    if not added:
        problems.extend('%s: %s is only for an added piece' % (piece['id'], name) for name in ('source', 'target', 'checked')
                        if name in piece)
    local = isinstance(source, dict) and set(source) == LOCAL_SOURCE[0]
    if local and added and piece['id'] != USER + str(source['sha256'])[:12]:
        problems.append('%s: the id of an added piece is user/ and the first 12 of its sha256' % piece['id'])
    # The values are joined into paths and shown on a page: a folder in a file name would also show the person's user name.
    if isinstance(source, dict):
        name, size, digest = source.get('file'), source.get('bytes'), source.get('sha256')
        if local and not (isinstance(name, str) and name not in ('', '.', '..') and not set('/\\:') & set(name)):
            problems.append('%s source: file is a name alone, without a folder' % piece['id'])
        if 'bytes' in source and not (type(size) is int and size > 0):
            problems.append('%s source: bytes is a whole number above 0' % piece['id'])
        if 'sha256' in source and not (isinstance(digest, str) and re.fullmatch('[0-9a-f]{64}', digest)):
            problems.append('%s source: sha256 is 64 lowercase hexadecimal digits' % piece['id'])
    if source is not None and not local and _fields(source, SOURCE, piece['id'] + ' source', problems):
        if not ('url' in source or {'host', 'repo', 'revision', 'file'} <= set(source)):
            problems.append('%s source: a url, or host, repo, revision and file' % piece['id'])
        if 'host' in source and source['host'] not in HOSTS:
            problems.append('%s source: unknown host %r' % (piece['id'], source['host']))
        _fields(source['license'], LICENSE, piece['id'] + ' license', problems)
        if 'made_from' in source:
            _fields(source['made_from'], MADE_FROM, piece['id'] + ' made_from', problems)
        if added and piece['id'] != USER + str(source['sha256'])[:12]:
            problems.append('%s: the id of an added piece is user/ and the first 12 of its sha256' % piece['id'])
    if 'target' in piece and piece['target'] not in TARGETS:
        problems.append('%s: unknown target %r' % (piece['id'], piece['target']))
    if 'checked' in piece:
        _fields(piece['checked'], CHECKED, piece['id'] + ' checked', problems)
    return True


def _file(path, problems):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        problems.append('%s: %s' % (path.name, type(error).__name__))
        return None


def load(root=ROOT):
    """{specs: {id: spec}, pieces: {id: piece}, rows: [...]}; Invalid with every problem found."""
    root, problems = Path(root), []
    specs, pieces = {}, {}
    for path in sorted((root / 'specs').glob('*.json')):
        spec = _file(path, problems)
        if spec is None or not _fields(spec, SPEC, path.name, problems):
            continue
        if spec['schema'] != SCHEMA or spec['id'] != path.stem:
            problems.append('%s: wrong schema or id' % path.name)
        for slot in spec['slots']:
            if _fields(slot, SLOT, path.name + ' slot', problems):
                check_params(slot['params'], path.name + ' ' + slot['id'], problems)
        specs[spec['id']] = spec
    for path in sorted((root / 'pieces').glob('*.json')):
        piece = _file(path, problems)
        if piece is None or not check_piece(piece, path.name, problems):
            continue
        if piece['id'].replace('/', '-') != path.stem:
            problems.append('%s: the id is %s' % (path.name, piece['id']))
        pieces[piece['id']] = piece
    recommended = _file(root / 'recommended.json', problems) or {}
    rows = recommended.get('rows', [])
    if not rows:
        problems.append('recommended.json: no rows')
    if not problems:
        _agree(specs, pieces, rows, problems)
    if problems:
        raise Invalid(problems)
    return published(dict(specs=specs, pieces=pieces, rows=rows))


def packages():
    """beside_models.json; {} where these files stand without it."""
    try:
        return json.loads((ROOT.parent / 'beside_models.json').read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}


def published(data):
    """The data with every piece planned whose package cannot be fetched from anywhere yet."""
    if not any('package' in piece for piece in data['pieces'].values()):
        return data
    listed = packages()
    models = listed.get('models', {}) if listed.get('repo') and listed.get('revision') else {}
    pieces = {identity: piece if 'package' not in piece or piece['package']['name'] in models.get(piece['package']['model'], {}).get('packages', {})
              else dict(piece, state='planned') for identity, piece in data['pieces'].items()}
    return dict(data, pieces=pieces)


def _agree(specs, pieces, rows, problems):
    """What one file says about another."""
    slots = {name: {slot['id']: slot for slot in spec['slots']} for name, spec in specs.items()}
    every = {slot for table in slots.values() for slot in table}

    def stands(identity, slot, where, planned=False):
        piece = pieces.get(identity)
        if piece is None:
            problems.append('%s: no piece %s' % (where, identity))
        elif slot not in piece['slots']:
            problems.append('%s: %s does not stand in %s' % (where, identity, slot))
        elif piece.get('state') == 'planned' and not planned:
            problems.append('%s: %s is only planned' % (where, identity))
        else:
            return piece
        return None

    def settings(piece, given):
        return {name: given.get(name, said['default']) for name, said in piece.get('params', {}).items()}

    def complete(stack, model, where, params, planned=False):
        table = slots[model]
        chosen_params = {}
        for identity, given in params.items():
            piece = pieces.get(identity)
            if piece is None or not any(identity in chosen for chosen in stack.values()):
                problems.append('%s: params of %s, which is not in the stack' % (where, identity))
                continue
            for name, value in given.items():
                said = piece.get('params', {}).get(name)
                if said is None or not fits(said, value):
                    problems.append('%s: %s cannot take %s=%r' % (where, identity, name, value))
        for slot, chosen in stack.items():
            if slot not in table:
                problems.append('%s: %s has no slot %s' % (where, model, slot))
                continue
            for identity in chosen:
                piece = stands(identity, slot, where, planned)
                if piece and model not in piece.get('fits', {}).get('model', [model]):
                    problems.append('%s: %s does not fit %s' % (where, identity, model))
        for slot, said in table.items():
            if said['required'] and not stack.get(slot):
                problems.append('%s: nothing in the required slot %s' % (where, slot))
        on = [pieces[identity] for chosen in stack.values() for identity in chosen if identity in pieces]
        for piece in on:
            got = settings(piece, params.get(piece['id'], {}))
            for rule in piece.get('rules', []):
                if rule['rule'] == 'two_pass_needs_steps' and got['two_pass'] and got['steps'] != rule['steps']:
                    problems.append('%s: two passes need %d steps' % (where, rule['steps']))
                if rule['rule'] == 'second_fewer_than_first' and got['two_pass'] and got['refine_steps'] != rule['unless'] \
                        and got['refine_steps'] >= got['steps']:
                    problems.append('%s: the second pass needs fewer steps than the first' % where)
            for need in piece.get('needs', []):
                others = [pieces[i] for i in stack.get(need['slot'], []) if i in pieces]
                if 'one_of' in need and not set(stack.get(need['slot'], [])) & set(need['one_of']):
                    problems.append('%s: %s needs one of %s in %s' % (where, piece['id'], ', '.join(need['one_of']), need['slot']))
                if 'params' in need and not any(all(settings(o, params.get(o['id'], {})).get(n) == v for n, v in need['params'].items())
                                                for o in others):
                    problems.append('%s: %s needs %s' % (where, piece['id'], need['params']))
            for rule in piece.get('excludes', []):
                if stack.get(rule['slot']):
                    problems.append('%s: %s runs with nothing in %s' % (where, piece['id'], rule['slot']))

    codes = {}
    for identity, piece in pieces.items():
        if 'code' in piece and codes.setdefault(piece['code'], identity) != identity:      # an added piece has none
            problems.append('%s: the code of %s' % (identity, codes[piece['code']]))
        problems.extend('%s: no slot %s' % (identity, slot) for slot in piece['slots'] + piece.get('overlaps', []) if slot not in every)
        problems.extend('%s: no model %s' % (identity, m) for m in piece.get('fits', {}).get('model', []) if m not in specs)
        for key in ('needs', 'excludes'):
            for rule in piece.get(key, []):
                slot = rule.get('slot')
                if slot not in every:
                    problems.append('%s %s: no slot %s' % (identity, key, slot))
                for other in rule.get('one_of', []):
                    stands(other, slot, '%s %s' % (identity, key))
                if 'params' in rule and not any(all(n in p.get('params', {}) and fits(p['params'][n], v) for n, v in rule['params'].items())
                                                for p in pieces.values() if slot in p['slots']):
                    problems.append('%s %s: nothing in %s takes these params' % (identity, key, slot))
        barred = {rule.get('slot') for rule in piece.get('excludes', [])}
        if barred & {rule.get('slot') for rule in piece.get('needs', [])}:
            problems.append('%s: needs and excludes the same slot' % identity)
    for name, spec in specs.items():
        for slot in spec['slots']:
            for identity in slot['fallback']:
                stands(identity, slot['id'], name + ' fallback')
            if slot['required'] and not slot['fallback']:
                problems.append('%s: the required slot %s has nothing to fall back on' % (name, slot['id']))
        stack = {}
        for identity in spec['original']:
            piece = pieces.get(identity)
            if piece is None:
                problems.append('%s original: no piece %s' % (name, identity))
                continue
            for slot in (s for s in piece['slots'] if s in slots[name]):
                if slot in stack and not slots[name][slot]['many']:
                    problems.append('%s original: two pieces in %s' % (name, slot))
                stack.setdefault(slot, []).append(identity)
        complete(stack, name, name + ' original', {}, planned=True)
    seen = []
    for number, row in enumerate(rows):
        where = 'recommended row %d' % number
        if not _fields(row, ROW, where, problems):
            continue
        model = row['when'].get('model')
        if model not in specs or 'tier' not in row['when']:
            problems.append('%s: no model or tier' % where)
            continue
        if row['when'] in seen:
            problems.append('%s: the same condition as an earlier row' % where)
        seen.append(row['when'])
        complete(row['stack'], model, where, row['params'])
