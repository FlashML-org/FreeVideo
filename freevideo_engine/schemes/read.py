"""Reads and checks the files beside this one. Standard library only: no torch, no network, nothing about this machine.

The fields
----------
specs/<model>.json: schema, id, kind, license, run.adapter, groups, stages, slots, compute, original.
    family: the video model the person chooses it by (video_models); not there: MiniMax H3's. One is read at a time (load).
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
    followed_by (the piece that takes its place in the list once that one is offered),
    needs_kernel, fits {model}, state ('planned'), fixed (cannot be taken off,
    and why), download (the kind of its own row in the download queue, for one that does not come with the model's files),
    package {model, name} (the same for one that beside_models.json lists: its files, sizes and hashes stand there alone; until
    they are published the piece is as good as planned), faster, overlaps, value, references (false: accel_known says what it means).
    A piece a person added: id user/<first 12 of the file's sha256>, no code, and source {host: huggingface|modelscope,
    repo, revision, file, bytes, sha256, license} or {url, bytes, sha256, license}; license {name, url, base};
    made_from {sha256, converter} in source for a file converted here; target video|image; checked {at, engine, result},
    the trial run, which another engine version owes again. The shipped ones use the model's own files and have none of these.
    No multipliers and no memory numbers: those belong to measured whole stacks.
loras.json: the acceleration LoRAs offered ready to use, a row each, in the order they are shown in: id, code, name, steps, shifts
    (of the picture's and the sound's time), renoise, refine_steps, moves_times, references (accel_known says what these mean), state 'planned' while its sampling tables or its trial film are missing, source (as an added piece's:
    the maker's own file at a fixed revision), also (the sha256 of the same LoRA in another format), package (its small difference
    to the model's INT8 weights, taken instead of the maker's file once beside_models.json lists it, or the only one there is
    where the maker publishes whole weights: no source then, and `maker` says {host, repo, revision, license} of those). Each becomes a piece
    like the model's own way of sampling, with these steps (steps_piece): nothing else has to be written for one more.
recommended.json: rows of {when {model, tier, ...machine}, stack {slot: [ids, the first usable is taken]},
    params {piece id: {name: value}}, evidence, since}; in a slot with `many` every id is put on."""
import copy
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
# Codes of pieces that were taken out. A share code must never come to mean another piece, so none is given out again.
RETIRED_CODES = (12, 13)
TYPES = ('int', 'number', 'bool', 'choice')
SPEC = ({'schema', 'id', 'kind', 'license', 'run', 'groups', 'stages', 'slots', 'compute', 'original'}, {'family', 'makers'})    # makers: whose it is, as component_licenses.makers says it
SLOT = ({'id', 'name', 'required', 'many', 'fallback', 'by', 'params'}, set())
PIECE = ({'id', 'version', 'slots', 'layer', 'bind', 'picture', 'saves', 'show'},
         {'value', 'where', 'params', 'rules', 'needs', 'excludes', 'suits', 'idle', 'needs_machine', 'needs_kernel', 'installed_not_offered', 'followed_by', 'fits', 'state',
          'faster', 'overlaps', 'download', 'package', 'source', 'target', 'checked', 'code', 'references'})
ROW = ({'when', 'stack', 'params', 'evidence', 'since'}, set())
PARAM = ({'type', 'default', 'ready'}, {'min', 'max', 'step', 'choices', 'ui_min', 'ui_max'})
LORA = ({'id', 'code', 'name', 'steps', 'shifts'}, {'source', 'renoise', 'moves_times', 'passes', 'refine_steps', 'references', 'also', 'package', 'state', 'maker'})
SOURCE = ({'bytes', 'sha256', 'license'}, {'host', 'repo', 'revision', 'file', 'url', 'made_from', 'modelscope'})
MODELSCOPE = ({'repo', 'revision'}, set())       # the same file, byte for byte, under the same name there
# A file the person already had in a folder of this computer: nobody published it to us, so there is no address and no
# licence to show. It never goes into a share code.
LOCAL_SOURCE = ({'file', 'bytes', 'sha256'}, set())
LICENSE = ({'name', 'url', 'base'}, set())
MADE_FROM = ({'sha256', 'converter'}, set())
CHECKED = ({'at', 'engine', 'result'}, set())
HOSTS = ('huggingface', 'modelscope')
TARGETS = ('video', 'image')
USER = 'user/'
PART = 'freevideo_engine.video_part:'       # the adapter of a model that is made in a process of its own
PLUGIN = 'plugin/'         # the code of a plugin (plugin_pieces)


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


def two_passes(first, second):
    """Why two passes cannot have these steps, or None. The rule and the words of the engine's two_pass.validate_steps, said here
    again: the launcher has this folder without the engine."""
    if type(first) is not int or first < 1:
        return 'First-pass steps must be a whole number from 1'
    if type(second) is not int or not 1 <= second <= 31:
        return 'Second-pass steps must be an integer between 1 and 31'
    return 'Second-pass steps must be fewer than first-pass steps' if second != 3 and second >= first else None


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
    elif piece['code'] in RETIRED_CODES:
        problems.append('%s: the code %d belonged to a piece that was taken out' % (piece['id'], piece['code']))
    problems.extend('%s: unknown saves %r' % (piece['id'], s) for s in piece['saves'] if s not in SAVES)
    problems.extend('%s: unknown machine field %s' % (piece['id'], k) for k in piece.get('needs_machine', {}) if k not in MACHINE)
    check_params(piece.get('params', {}), piece['id'], problems)
    steps = [said.get('default') if isinstance(said := piece.get('params', {}).get(name), dict) else None for name in ('steps', 'refine_steps', 'two_pass')]
    if steps[2] is True and None not in steps and (wrong := two_passes(*steps[:2])):        # what a piece starts with must run
        problems.append('%s: %s' % (piece['id'], wrong))
    for key in ('needs', 'excludes'):
        for rule in piece.get(key, []):
            if set(rule.get('source', {})) != {'file', 'says'}:
                problems.append('%s: every %s names where the engine refuses it' % (piece['id'], key))
    if piece.get('references', False) is not False:         # one that takes them says nothing
        problems.append('%s: references is false, or not there' % piece['id'])
    if 'package' in piece:
        package = piece['package']
        if added or 'download' in piece or not isinstance(package, dict) or set(package) != {'model', 'name'} \
                or not all(isinstance(value, str) and re.fullmatch('[a-z0-9][a-z0-9.-]*', value) for value in package.values()):
            problems.append('%s package: the model and the name of a package of beside_models.json, on a shipped piece without a download' % piece['id'])
    source = piece.get('source')
    if added and source is None:
        problems.append('%s: an added piece says where its file is from' % piece['id'])
    if not added:
        problems.extend('%s: %s is only for an added piece' % (piece['id'], name) for name in ('target', 'checked') if name in piece)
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
    if local and not added:
        problems.append('%s source: a shipped piece says where its file can be fetched' % piece['id'])
    if source is not None and not local and _fields(source, SOURCE, piece['id'] + ' source', problems):
        if not ('url' in source or {'host', 'repo', 'revision', 'file'} <= set(source)):
            problems.append('%s source: a url, or host, repo, revision and file' % piece['id'])
        if 'host' in source and source['host'] not in HOSTS:
            problems.append('%s source: unknown host %r' % (piece['id'], source['host']))
        _fields(source['license'], LICENSE, piece['id'] + ' license', problems)
        if 'modelscope' in source:
            _fields(source['modelscope'], MODELSCOPE, piece['id'] + ' modelscope', problems)
        if 'made_from' in source:
            _fields(source['made_from'], MADE_FROM, piece['id'] + ' made_from', problems)
        if added and piece['id'] != USER + str(source['sha256'])[:12]:
            problems.append('%s: the id of an added piece is user/ and the first 12 of its sha256' % piece['id'])
    if 'target' in piece and piece['target'] not in TARGETS:
        problems.append('%s: unknown target %r' % (piece['id'], piece['target']))
    if 'checked' in piece:
        _fields(piece['checked'], CHECKED, piece['id'] + ' checked', problems)
    return True


_texts = {}          # {a file that comes with the program: its text}: an open page asks for all thirty of them several times a minute


def _text(path):
    if path not in _texts:
        text = path.read_text(encoding='utf-8')
        if ROOT not in path.parents:
            return text
        _texts[path] = text
    return _texts[path]


def _file(path, problems):
    try:
        return json.loads(_text(path))
    except (OSError, ValueError) as error:
        problems.append('%s: %s' % (path.name, type(error).__name__))
        return None


def loras(root=ROOT):
    """The rows of loras.json; [] where there is none."""
    try:
        return json.loads((Path(root) / 'loras.json').read_text(encoding='utf-8'))['rows']
    except FileNotFoundError:
        return []


EIGHT_FIRST = dict(rule='two_pass_needs_steps', steps=8, source=dict(file='two_pass.py', says='TWO_PASS_BASE_STEPS = 8'))


def eight_first(data):
    """The pieces where a request cannot say that its steps are a level's (without the acceleration page, as on a Mac): two passes
    are made there with eight first-pass steps only."""
    def ruled(piece):
        two = 'two_pass' in piece.get('params', {}) and piece.get('rules') and not any(rule['rule'] == EIGHT_FIRST['rule'] for rule in piece['rules'])
        return dict(piece, rules=[copy.deepcopy(EIGHT_FIRST), *piece['rules']]) if two else piece
    return dict(data, pieces={identity: ruled(piece) for identity, piece in data['pieces'].items()})


SECOND = ('two_pass', 'refine_steps', 'upscale')      # what a sampler piece says of the second pass


def steps_piece(own, steps, passes=2, refine=None):
    """{layer, bind, picture, saves, fits, params, rules} of a LoRA that makes videos in `steps` steps: like the model's own way of
    sampling (the piece `own`), where that has one count of its own. `refine`: the one count of its second pass, where it names one."""
    params, rules = copy.deepcopy(own['params']), [copy.deepcopy(rule) for rule in own['rules']
                                                     if 'weights' not in rule and rule['rule'] != 'two_pass_from_steps']
    if 'two_pass' in params and not any(rule['rule'] == 'two_pass_needs_steps' for rule in rules):
        # The model itself goes in two passes from any count; with a LoRA only from the usual one.
        rules.insert(0, copy.deepcopy(EIGHT_FIRST))
    if 'package' in own:
        params['steps'].update(min=steps, max=steps)
        for rule in rules:
            if rule['rule'] == 'two_pass_needs_steps':
                rule['steps'] = steps
    if passes == 1:                     # nothing of a second pass is there to choose
        params = {name: said for name, said in params.items() if name not in SECOND}
        rules = [rule for rule in rules if rule['rule'] not in ('two_pass_needs_steps', 'second_fewer_than_first')]
    elif refine is not None:
        params['refine_steps'].update(min=refine, max=refine, default=refine)
    params['steps']['default'] = min(params['steps']['max'], max(params['steps']['min'], steps))
    return dict(layer=own['layer'], bind='weights', picture='changes', saves=['steps'], fits=copy.deepcopy(own['fits']), params=params, rules=rules)


def _offered(root, specs, pieces, problems):
    """{id: piece} of loras.json."""
    out = {}
    try:
        rows = loras(root)
    except (OSError, ValueError, KeyError, TypeError) as error:
        problems.append('loras.json: %s' % type(error).__name__)
        return out
    model, own = next(((name, pieces.get(slot['fallback'][0])) for name, spec in specs.items() for slot in spec['slots']
                       if slot['id'] == 'sampler' and slot['fallback'] and 'package' in pieces.get(slot['fallback'][0], {})), (None, None))
    for row in rows:
        where = 'loras.json %s' % (row.get('id') if isinstance(row, dict) else row)
        if not _fields(row, LORA, where, problems):
            continue
        if own is None or not str(row['id']).startswith('sampler/'):
            problems.append('%s: no model takes it' % where)
            continue
        piece = dict(steps_piece(own, row['steps'], row.get('passes', 2), row.get('refine_steps')), id=row['id'], code=row['code'], version=1, slots=['sampler'],
                     show=dict(name=row['name'], line=dict(words='scheme.' + row['id'].replace('/', '.'))))
        if 'source' in row:
            piece['source'] = copy.deepcopy(row['source'])
        elif 'package' not in row:
            problems.append('%s: no file' % where)
        if 'package' in row:
            piece['package'] = dict(model=model, name=row['package'])
        if 'references' in row:
            piece['references'] = row['references']
        if 'state' in row or row.get('moves_times'):        # without sampling tables of its own it is not offered
            piece['state'] = 'planned'
        if row['id'] in pieces or row['id'] in out:
            problems.append('%s: twice' % where)
        if check_piece(piece, where, problems):
            out[row['id']] = piece
    return out


def of_file(data, sha256):
    """The id of the piece an installation brings for the file with this sha256 (or its first digits); None: it has none."""
    return next((identity for identity, piece in data['pieces'].items() if not identity.startswith(USER) and piece.get('state') != 'planned'
                 and str((piece.get('source') or {}).get('sha256')).startswith(sha256)), None) if sha256 else None


OWN = 'h3'          # the family of everything that names none


def families(root=ROOT):
    """The families there are specs of, the usual one first."""
    found = {json.loads(path.read_text(encoding='utf-8')).get('family', OWN) for path in (Path(root) / 'specs').glob('*.json')}
    return sorted(found, key=lambda name: (name != OWN, name))


def of_family(data, family):
    """Only what a model of this family can have: one of another never comes up as a choice, an estimate or a start of it."""
    specs = {name: spec for name, spec in data['specs'].items() if spec.get('family', OWN) == family}
    rows = [row for row in data['rows'] if row['when']['model'] in specs]
    # A piece that names no model goes with the usual family; with another one where that one names the piece.
    named = {identity for spec in specs.values() for identity in (*spec['original'], *(i for slot in spec['slots'] for i in slot['fallback']))} \
        | {identity for row in rows for ids in row['stack'].values() for identity in ids}

    def belongs(identity, piece):
        model = piece.get('value', {}).get('spec') if 'model' in piece['slots'] else None
        fits = [model] if model else piece.get('fits', {}).get('model')
        return bool(set(fits) & set(specs)) if fits is not None else family == OWN or identity in named
    pieces = {identity: piece for identity, piece in data['pieces'].items() if belongs(identity, piece)}
    # The kernels that were looked for on this computer are those of the engine, and PyTorch for Windows has not all of them. A model made
    # in a process of its own (video_part) computes its attention there, with whatever it finds: none of them decides what it can do.
    if specs and all(spec['run']['adapter'].startswith(PART) for spec in specs.values()):
        pieces = {identity: {name: value for name, value in piece.items() if name != 'needs_kernel'} for identity, piece in pieces.items()}
    return dict(data, specs=specs, rows=rows, pieces=pieces)


def load(root=ROOT, family=OWN):
    """{specs: {id: spec}, pieces: {id: piece}, rows: [...], order: [ids of loras.json]} of one family (None: of all);
    Invalid with every problem found in any of them."""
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
    if not problems:
        pieces.update(_offered(root, specs, pieces, problems))
    recommended = _file(root / 'recommended.json', problems) or {}
    rows = recommended.get('rows', [])
    if not rows:
        problems.append('recommended.json: no rows')
    if not problems:
        _agree(specs, pieces, rows, problems)
    if problems:
        raise Invalid(problems)
    data = published(dict(specs=specs, pieces=pieces, rows=rows, order=[row['id'] for row in loras(root)]))
    if family is None:
        return data
    data = of_family(data, family)
    return _with_plugins(data) if root == ROOT else data


def _with_plugins(data):
    """And what plugins bring to these models; the data itself where there is none, or only this folder is here (the launcher's)."""
    try:
        from ..plugin_pieces import joined
    except ImportError:
        return data
    return joined(data)


def packages():
    """beside_models.json; {} where these files stand without it."""
    try:
        return json.loads((ROOT.parent / 'beside_models.json').read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}


def published(data):
    """The data with every piece planned whose package cannot be fetched from anywhere yet. One that names its maker's file too is
    that file until then, and planned as long as there is no model it can stand on. Invalid: a piece and its package
    do not name the same count of steps for the second pass (3 where the package names none)."""
    if not any('package' in piece for piece in data['pieces'].values()):
        return data
    listed, problems = packages(), []
    for identity, piece in data['pieces'].items():
        named = piece.get('package') or {}
        lora = listed.get('models', {}).get(named.get('model'), {}).get('packages', {}).get(named.get('name'), {}).get('lora')
        said = piece.get('params', {}).get('refine_steps')
        if lora and said:
            first, count = (default if lora.get(name) is None else lora[name] for name, default in (('steps', 8), ('refine_steps', 3)))
            if wrong := two_passes(first, count):
                problems.append('%s package: %s' % (identity, wrong))
            elif said['default'] != count:
                problems.append('%s: %r steps in the second pass, and %d in its package' % (identity, said['default'], count))
    if problems:
        raise Invalid(problems)
    models = listed.get('models', {}) if listed.get('repo') and listed.get('revision') else {}
    def now(piece):
        if 'package' not in piece:
            return piece
        there = piece['package']['name'] in models.get(piece['package']['model'], {}).get('packages', {})
        if 'source' in piece:
            return {name: value for name, value in piece.items() if name != ('source' if there else 'package')}
        return piece if there else dict(piece, state='planned')
    pieces = {identity: now(piece) for identity, piece in data['pieces'].items()}
    models = {piece['value']['spec'] for piece in pieces.values() if 'model' in piece['slots'] and piece.get('state') != 'planned' and 'value' in piece}
    pieces = {identity: dict(piece, state='planned') if 'source' in piece and not set(piece.get('fits', {}).get('model', models)) & models else piece
              for identity, piece in pieces.items()}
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
                if rule['rule'] == 'two_pass_from_steps' and got['two_pass'] and got['steps'] < rule['steps']:
                    problems.append('%s: two passes need at least %d steps' % (where, rule['steps']))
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
