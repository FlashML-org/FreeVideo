"""Puts a stack of pieces together: start, fit, unfit and resolve. Standard library only: no torch, no files, no network.

Every function takes the data `read.load()` returns and changes none of its arguments.
A stack is a list of entries {slot, id, by: person|auto|start, params?, where?, on?}.
A machine is {vendor, arch, installed, kernels}.
"""
import copy
import hashlib
import json
import math

from . import read

PERSON, AUTO, START = WHO = ('person', 'auto', 'start')


# ---- what the data says -------------------------------------------------------------------------------------------

def _spec(data, stack):
    """The spec a stack is for: named by its model entry, else the fullest one every entry fits."""
    specs, pieces = data['specs'], data['pieces']
    for entry in stack:
        piece = pieces.get(entry.get('id'))
        name = (piece or {}).get('value', {}).get('spec') if entry.get('slot') == 'model' else None
        if name in specs:
            return specs[name]
    found = []
    for name in sorted(specs):
        table = {slot['id'] for slot in specs[name]['slots']}
        if all(e.get('slot') in table and _fits(data, specs[name], e.get('id')) for e in stack):
            found.append(specs[name])
    pool = found or [specs[name] for name in sorted(specs)]
    return max(pool, key=lambda spec: len(spec['slots']))


def _slot(spec, name):
    for slot in spec['slots']:
        if slot['id'] == name:
            return slot
    return None


def _fits(data, spec, piece_id):
    piece = data['pieces'].get(piece_id)
    return piece is not None and spec['id'] in piece.get('fits', {}).get('model', [spec['id']])


def _stands(data, spec, slot, piece_id):
    """Whether a piece may stand in a slot of this spec."""
    piece = data['pieces'].get(piece_id)
    if piece is None or slot not in piece['slots'] or _slot(spec, slot) is None or not _fits(data, spec, piece_id):
        return False
    if slot == 'model':
        return piece.get('value', {}).get('spec') == spec['id']
    return True


def _definitions(data, spec, slot, piece_id):
    piece = data['pieces'].get(piece_id) or {}
    found = dict((_slot(spec, slot) or {}).get('params', {}))
    found.update(piece.get('params', {}))
    return found


def _eff(data, spec, entry):
    """The params a piece really has: the value, or the defaults under the entry's own (not-ready ones ignored)."""
    piece = data['pieces'].get(entry['id'])
    if piece is None:
        return {}
    if 'value' in piece:
        return dict(piece['value'])
    defs = _definitions(data, spec, entry['slot'], entry['id'])
    out = {name: said['default'] for name, said in defs.items()}
    for name, value in entry.get('params', {}).items():
        if name in defs and defs[name]['ready']:
            out[name] = value
    return out


def _takes(data, spec, slot, piece_id, params):
    defs = _definitions(data, spec, slot, piece_id)
    return all(name in defs and read.fits(defs[name], value) for name, value in params.items())


def _active(entry):
    return entry.get('on', True)


def _matches(have, want):
    return all(have.get(name) == value for name, value in want.items())


def usable(data, piece_id, machine):
    """None, or why the piece cannot be used on this machine."""
    piece = data['pieces'].get(piece_id)
    if piece is None:
        return 'unknown'
    gone = (piece.get('brought') or {}).get('gone')        # it was there once (plugin_pieces)
    if gone:
        return {'off': 'plugin_off', 'stopped': 'plugin_stopped'}.get(gone, 'plugin_removed')
    if piece.get('state') == 'planned':
        return 'planned'
    if (piece.get('brought') or {}).get('failed'):
        return 'failed'             # two videos in a row (plugin_trouble)
    if 'needs_kernel' in piece and piece['needs_kernel'] not in (machine.get('kernels') or ()):
        return 'kernel'
    need = piece.get('needs_machine', {})
    for name in sorted(need, key='installed'.__ne__):
        have = machine.get(name)            # several: any of them, such as the precisions there are, or a computer not looked at yet
        have = list(have) if isinstance(have, (list, tuple, set, frozenset)) else [have]
        if not any(item in need[name] for item in have):
            return 'not_installed' if name == 'installed' else 'machine'
    return None


def _candidates(data, spec, slot, ids, machine):
    return [i for i in ids if _stands(data, spec, slot, i) and usable(data, i, machine) is None]


MOST = 64       # entries read of one stack; a real one has about ten
FIELDS = ('slot', 'id', 'by', 'params', 'where', 'on')


def _entries(stack):
    """The entries of a stack that may come from anywhere as (readable ones, what was dropped): one that is not made as an entry
    is gives a reason, never an error. One that does not say who chose it counts as part of what one starts with."""
    kept, dropped = [], []
    for entry in (stack if isinstance(stack, (list, tuple)) else [])[:MOST]:
        row = {name: entry[name] for name in FIELDS if name in entry} if isinstance(entry, dict) else {}
        params, where = row.get('params', {}), row.get('where', {})
        if not (isinstance(row.get('slot'), str) and isinstance(row.get('id'), str) and isinstance(row.get('on', True), bool)
                and isinstance(params, dict) and isinstance(where, dict) and all(isinstance(places, list) for places in where.values())):
            dropped.append(dict({name: row[name][:80] if isinstance(row.get(name), str) else None for name in ('slot', 'id')}, reason='unreadable'))
            continue
        if row.get('by') not in WHO:
            row['by'] = START
        kept.append(row)
    return kept, dropped


def _where(entry):
    return entry.get('where') or {}


# ---- start --------------------------------------------------------------------------------------------------------

def _asked(value, want):
    return want == value or (isinstance(want, list) and value in want)


def start(data, model, tier, machine):
    """The stack a model starts with for a tier on this machine; [] when a piece it names has nothing usable here."""
    spec = data['specs'].get(model)
    if spec is None:
        return []
    asked = dict(machine)
    asked.update(model=model, tier=tier)
    chosen, params = {}, {}
    if tier == 'original':
        for identity in spec['original']:
            piece = data['pieces'].get(identity)
            for slot in (piece or {}).get('slots', []):
                if _stands(data, spec, slot, identity):
                    if usable(data, identity, machine):
                        return []
                    chosen.setdefault(slot, []).append(identity)
    else:
        rows = [r for r in data['rows'] if all(k in asked and _asked(asked[k], v) for k, v in r['when'].items())]
        row = next((r for r in rows if all(_candidates(data, spec, slot, ids, machine) for slot, ids in r['stack'].items())), None)
        if rows and row is None:
            return []
        if row is not None:
            params = row.get('params', {})
            for slot in spec['slots']:
                ids = _candidates(data, spec, slot['id'], row['stack'].get(slot['id'], []), machine)
                if ids:
                    chosen[slot['id']] = ids if slot['many'] else ids[:1]
        else:
            for slot in spec['slots']:
                ids = _candidates(data, spec, slot['id'], slot['fallback'], machine)
                if ids:
                    chosen[slot['id']] = ids[:1]
    stack = []
    for slot in spec['slots']:
        for identity in chosen.get(slot['id'], []):
            entry = {'slot': slot['id'], 'id': identity, 'by': START}
            if params.get(identity):
                entry['params'] = copy.deepcopy(params[identity])
            stack.append(entry)
    work = _Work(data, spec, stack, machine, shared=True)
    work.settle()
    return work.stack


# ---- the settling of a stack --------------------------------------------------------------------------------------

class _Work:
    """A copy of a stack being brought to a steady state."""

    def __init__(self, data, spec, stack, machine, shared=False):
        self.data, self.spec, self.machine = data, spec, machine
        self.stack = list(stack) if shared else copy.deepcopy(list(stack))
        self.fresh = []
        self.brought, self.taken = [], []
        self.failed = False

    # small helpers
    def piece(self, entry):
        return self.data['pieces'].get(entry['id'], {})

    def eff(self, entry):
        return _eff(self.data, self.spec, entry)

    def in_slot(self, slot, only_active=True):
        return [e for e in self.stack if e['slot'] == slot and (_active(e) or not only_active)]

    def many(self, slot):
        return bool((_slot(self.spec, slot) or {}).get('many'))

    def required(self, slot):
        return bool((_slot(self.spec, slot) or {}).get('required'))

    def is_fresh(self, entry):
        return any(entry is e for e in self.fresh)

    def mark(self, entry):
        if not self.is_fresh(entry):
            self.fresh.append(entry)

    def take(self, entry, reason):
        self.stack = [e for e in self.stack if e is not entry]
        self.fresh = [e for e in self.fresh if e is not entry]
        self.taken.append({'id': entry['id'], 'by': entry['by'], 'reason': reason})

    def part(self):
        """Two that cannot stand together in a stack from elsewhere: the person's stays, else the one that says so."""
        for entry in list(self.stack):
            for rule in self.piece(entry).get('excludes', []):
                for other in self.in_slot(rule['slot']):
                    if any(entry is e for e in self.stack) and any(other is e for e in self.stack):
                        self.take(entry if other['by'] == PERSON and entry['by'] != PERSON else other, 'lost_needs')

    def meets(self, rule):
        entries = self.in_slot(rule['slot'])
        if 'one_of' in rule:
            return any(e['id'] in rule['one_of'] for e in entries)
        return any(_matches(self.eff(e), rule['params']) for e in entries)

    def put(self, slot, identity, params, reason):
        """A piece brought by 'auto'; in a slot with one place it replaces what stands there."""
        entry = {'slot': slot, 'id': identity, 'by': AUTO}
        if params:
            entry['params'] = copy.deepcopy(params)
        old = self.in_slot(slot, False)
        if self.many(slot):
            old = [e for e in old if e['id'] == identity]
        at = len(self.stack)
        if old:
            at = min(i for i, e in enumerate(self.stack) if any(e is o for o in old))
            for o in old:
                self.take(o, reason)
            at = min(at, len(self.stack))
        self.stack.insert(at, entry)
        self.brought.append(identity)
        self.mark(entry)
        return entry

    def change(self, entry, params, reason='params'):
        """Sets params on an entry; True when that changed what it runs with."""
        before = self.eff(entry)
        merged = dict(entry.get('params', {}))
        merged.update(params)
        trial = dict(entry, params=merged)
        if _eff(self.data, self.spec, trial) == before:
            return False
        self.taken.append({'id': entry['id'], 'by': entry['by'], 'reason': reason})
        entry['params'] = merged
        entry['by'] = AUTO
        self.mark(entry)
        return True

    def pieces_for(self, slot, params):
        spec = self.spec
        ids = list((_slot(spec, slot) or {}).get('fallback', []))
        ids += sorted(i for i, p in self.data['pieces'].items() if slot in p['slots'] and i not in ids)
        found = _candidates(self.data, spec, slot, ids, self.machine)
        return [i for i in found if _takes(self.data, spec, slot, i, params)]

    def satisfy(self, rule):
        slot = rule['slot']
        if 'one_of' in rule:
            found = _candidates(self.data, self.spec, slot, rule['one_of'], self.machine)
            if not found:
                return False
            self.put(slot, found[0], None, 'needed')
            return True
        for entry in self.in_slot(slot):
            if _takes(self.data, self.spec, slot, entry['id'], rule['params']):
                return self.change(entry, rule['params'])
        found = self.pieces_for(slot, rule['params'])
        if not found:
            return False
        self.put(slot, found[0], rule['params'], 'needed')
        return True

    def unmet(self, entry):
        piece = self.piece(entry)
        return [r for r in piece.get('needs', []) if not self.meets(r)]

    # the steps
    def step_a(self):
        for entry in list(self.fresh):
            if not any(entry is e for e in self.stack) or not _active(entry):
                continue
            for rule in self.unmet(entry):
                if not self.satisfy(rule):
                    self.failed = True
                return True
        return False

    def step_b(self):
        for fresh in list(self.fresh):
            for rule in self.piece(fresh).get('excludes', []):
                for entry in list(self.in_slot(rule['slot'], False)):
                    if not self.is_fresh(entry):
                        self.take(entry, 'lost_needs')
                        return True
        # The other way round as well: the last one put on stands, whichever of the two says they cannot be together.
        for entry in list(self.stack):
            if not self.is_fresh(entry) and _active(entry) and any(
                    self.is_fresh(e) and _active(e) for rule in self.piece(entry).get('excludes', []) for e in self.in_slot(rule['slot'])):
                self.take(entry, 'lost_needs')
                return True
        for entry in list(self.stack):
            if self.is_fresh(entry) or not _active(entry):
                continue
            for rule in self.unmet(entry):
                if 'params' in rule and self.required(rule['slot']):
                    for other in self.in_slot(rule['slot']):
                        if not self.is_fresh(other) and _takes(self.data, self.spec, rule['slot'], other['id'], rule['params']):
                            if self.change(other, rule['params']):
                                return True
                self.take(entry, 'lost_needs')
                return True
        return False

    def step_c(self):
        for slot in self.spec['slots']:
            if slot['required'] and not self.in_slot(slot['id'], False):
                found = _candidates(self.data, self.spec, slot['id'], slot['fallback'], self.machine)
                if found:
                    self.put(slot['id'], found[0], None, 'needed')
                    return True
        return False

    def settle(self):
        for _ in range(200):
            if not (self.step_a() or self.step_b() or self.step_c()):
                break
        else:
            self.failed = True
        for entry in self.stack:
            if _active(entry) and self.unmet(entry):
                self.failed = True
            for rule in self.piece(entry).get('excludes', []):
                if _active(entry) and self.in_slot(rule['slot'], False):
                    self.failed = True


def _second_ok(data, spec, stack):
    """False when a sampler asks for a second pass with as many steps as the first."""
    for entry in stack:
        piece = data['pieces'].get(entry['id'], {})
        for rule in piece.get('rules', []):
            if rule['rule'] != 'second_fewer_than_first':
                continue
            got = _eff(data, spec, entry)
            if got.get('two_pass') and got.get('refine_steps') != rule['unless'] and got.get('refine_steps') >= got.get('steps'):
                return False
    return True


def _one_pass(piece, own, got):
    """Whether two passes asked for of a sampler are made as one: with another count of steps than it needs, fewer than it
    needs, or where a stack names
    other steps than the usual ones and does not say itself that it wants two."""
    if not got.get('two_pass'):
        return False
    said = piece.get('params', {}).get('steps')
    if said is not None and 'two_pass' not in own and got.get('steps') != said['default']:
        return True
    return any(rule['rule'] == 'two_pass_needs_steps' and got.get('steps') != rule['steps']
               or rule['rule'] == 'two_pass_from_steps' and got.get('steps', 0) < rule['steps'] for rule in piece.get('rules', []))


def _result(stack, work=None, notes=()):
    return {'stack': copy.deepcopy(list(stack)), 'brought': list(work.brought) if work else [],
            'taken_off': list(work.taken) if work else [], 'notes': list(notes)}


def fit(data, stack, entry, machine):
    """Puts an entry on as the person's own and settles what it needs and excludes."""
    stack = _entries(stack)[0]
    spec = _spec(data, stack)
    slot, identity = entry.get('slot'), entry.get('id')
    if identity not in data['pieces']:
        return _result(stack, notes=['unknown'])
    if not _stands(data, spec, slot, identity):
        return _result(stack, notes=['misplaced'])
    why = usable(data, identity, machine)
    if why:
        return _result(stack, notes=[why])
    if entry.get('params') and (check_params(data, identity, entry['params'], slot)):
        return _result(stack, notes=['params'])
    new = copy.deepcopy(entry)
    new['by'] = PERSON
    if not spec_many(spec, slot):
        new.pop('on', None)
    work = _Work(data, spec, stack, machine)
    same = [e for e in work.stack if e['slot'] == slot]
    if spec_many(spec, slot):
        same = [e for e in same if e['id'] == identity]
    elif same and not (len(same) == 1 and _where(same[0]) == _where(new)):
        return _result(stack, notes=['not_ready'])
    if same:
        at = work.stack.index(same[0])
        work.stack[at:at + 1] = [new]
        for extra in same[1:]:
            work.stack = [e for e in work.stack if e is not extra]
    else:
        work.stack.append(new)
    work.mark(new)
    work.settle()
    if work.failed:
        return _result(stack, notes=['needs'])
    old = {(e['slot'], e['id'], json.dumps(e.get('params'), sort_keys=True)) for e in stack}
    if not _second_ok(data, spec, [e for e in work.stack
                                    if (e['slot'], e['id'], json.dumps(e.get('params'), sort_keys=True)) not in old]):
        return _result(stack, notes=['second_steps'])
    return _result(work.stack, work)


def spec_many(spec, slot):
    return bool((_slot(spec, slot) or {}).get('many'))


def unfit(data, stack, slot, piece_id, machine):
    """Takes a piece off and settles what stood there because of it."""
    stack = _entries(stack)[0]
    spec = _spec(data, stack)
    here = [e for e in stack if e['slot'] == slot and e['id'] == piece_id]
    if not here:
        return _result(stack, notes=['absent'])
    if (_slot(spec, slot) or {}).get('required'):
        return _result(stack, notes=['required'])
    work = _Work(data, spec, stack, machine)
    work.stack = [e for e in work.stack if not (e['slot'] == slot and e['id'] == piece_id)]
    work.settle()
    if work.failed:
        return _result(stack, notes=['needs'])
    return _result(work.stack, work)


def spec_of(data, stack):
    """The spec of the model a stack is for."""
    return _spec(data, _entries(stack)[0])


def rebase(data, stack, piece_id, tier, machine):
    """The stack on another model: what that model starts with for a tier, and on it every piece the person chose that can stand
    there, each put on as `fit` does. The rest is named in taken_off with the reason `fit` gives."""
    stack = _entries(stack)[0]
    piece = data['pieces'].get(piece_id)
    if piece is None:
        return _result(stack, notes=['unknown'])
    spec = data['specs'].get(piece.get('value', {}).get('spec'))
    if spec is None or 'model' not in piece['slots'] or spec['kind'] != _spec(data, stack)['kind']:
        return _result(stack, notes=['misplaced'])
    why = usable(data, piece_id, machine)
    if why:
        return _result(stack, notes=[why])
    new = start(data, spec['id'], tier, machine)
    if not new:
        return _result(stack, notes=['needs'])
    out = _result(new)
    if any(slot['required'] and not any(e['slot'] == slot['id'] for e in new) for slot in spec['slots']):
        return _result(stack, notes=['needs'])
    for entry in out['stack']:
        if entry['id'] == piece_id:
            entry['by'] = PERSON
    for entry in stack:
        if entry['by'] != PERSON or entry['slot'] == 'model':
            continue
        got = fit(data, out['stack'], entry, machine)
        if got['notes']:
            out['taken_off'].append({'id': entry['id'], 'by': PERSON, 'reason': got['notes'][0]})
        else:
            out['stack'] = got['stack']
            out['brought'] += got['brought']
            out['taken_off'] += got['taken_off']
    return out


# ---- resolve ------------------------------------------------------------------------------------------------------

def _why_off(data, spec, entry, machine):
    """Why an entry of a stack that may come from elsewhere is left out, or None."""
    if entry['id'] not in data['pieces']:
        return 'unknown'
    if not _stands(data, spec, entry['slot'], entry['id']):
        return 'misplaced'
    if not _active(entry):
        return 'off'
    if check_params(data, entry['id'], entry.get('params') or {}, entry['slot']):
        return 'params'
    if not _second_ok(data, spec, [entry]):
        return 'second_steps'
    return usable(data, entry['id'], machine)


def _strongest(order, found):
    return max(found, key=order.index) if found else order[0]


def _run(data, stack, machine, light=False):
    stack, off = (stack, []) if light else _entries(stack)
    spec = _spec(data, stack)
    pieces = data['pieces']
    notes, live = set(), []
    for entry in stack:
        if light:
            live.append(entry)
            continue
        why = _why_off(data, spec, entry, machine)
        if why:
            off.append({'slot': entry['slot'], 'id': entry['id'], 'reason': why})
        else:
            live.append(entry)
    work = _Work(data, spec, live, machine, shared=light)
    if not light:
        work.part()
        work.settle()
        off += [{'slot': next((e['slot'] for e in live if e['id'] == t['id']), None), 'id': t['id'], 'reason': t['reason']} for t in work.taken]
        live = work.stack
    sampler, second = {}, {}
    for entry in live:
        if entry['slot'] == 'sampler':
            sampler = _eff(data, spec, entry)
            second = {name: value for name, value in _eff(data, spec, {'slot': 'sampler', 'id': entry['id']}).items() if name in ('refine_steps', 'upscale')}
            if _one_pass(pieces[entry['id']], entry.get('params', {}), sampler):
                sampler['two_pass'] = False
                notes.add((entry['id'], 'one_pass'))
            break
    passes = 2 if sampler.get('two_pass') else 1
    ranked, plain = {}, set()
    for number, entry in enumerate(live):
        piece = pieces[entry['id']]
        slot = _slot(spec, entry['slot']) or {'many': False, 'by': []}
        ready = {b['name'] for b in slot['by'] if b['ready']}
        asked = _where(entry)
        for name in asked:
            if name not in ready:
                notes.add((entry['id'], 'not_ready'))
        for name in entry.get('params', {}):
            said = _definitions(data, spec, entry['slot'], entry['id']).get(name)
            if said is not None and not said['ready']:
                notes.add((entry['id'], 'not_ready'))
        limits = dict(piece.get('where', {}))
        limits.update({k: v for k, v in asked.items() if k in ready})
        if slot['many']:
            keys = [(entry['id'], 1)]
        elif any(b['name'] == 'pass' for b in slot['by']):
            keys = [('%s/%d' % (entry['slot'], p), p) for p in range(1, passes + 1)]
        else:
            keys = [(entry['slot'], 1)]
        for key, place in keys:
            if slot['many']:
                plain.add(key)
            if place in limits.get('pass', [place]):
                ranked.setdefault(key, []).append((not limits, number, entry))
    used, winners = {}, []
    for key in sorted(ranked):
        _, _, entry = min(ranked[key], key=lambda item: item[:2])
        used[key] = {'id': entry['id'], 'by': entry['by']}
        winners.append(entry)
    for entry in live:
        if not any(entry is w for w in winners):
            off.append({'slot': entry['slot'], 'id': entry['id'], 'reason': 'covered'})
    fast = []
    for e in winners:
        if pieces[e['id']].get('faster') and not any(e is f for f in fast):
            fast.append(e)
    places = {}
    for key in used:
        if key in plain:
            continue
        entry = min(ranked[key], key=lambda item: item[:2])[2]
        usual = _eff(data, spec, {'slot': entry['slot'], 'id': entry['id']})
        moved = {name: value for name, value in _eff(data, spec, entry).items() if value != usual[name]}
        places[key] = [entry['id'], pieces[entry['id']]['version']] + ([moved] if moved and entry['slot'] != 'sampler' else [])
    # What a second pass would have been set to is no part of a video of one: however it was turned off, that is the same video.
    payload = {'used': places, 'sampler': dict(sampler, **second) if sampler.get('two_pass') is False else sampler, 'faster': sorted({e['id'] for e in fast})}
    if light:
        return {'payload': payload}
    won = []
    for entry in winners:
        if not any(entry is w for w in won):
            won.append(entry)
    for entry in won:
        piece = pieces[entry['id']]
        for rule in piece.get('idle', []):
            if sampler.get('steps') is not None and sampler['steps'] < rule['steps_below']:
                notes.add((entry['id'], 'no_effect'))
        for slot in piece.get('overlaps', []):
            if any(e['slot'] == slot for e in live):
                notes.add((entry['id'], 'overlaps'))
    short = None
    for entry in won:
        if entry['slot'] == 'precision':
            short = entry['id'].split('/')[-1]
    asked = {'precision': short, 'arch': machine.get('arch')}
    compute = next((r['value'] for r in spec['compute'] if all(asked.get(k) in v for k, v in r['when'].items())), None)
    # Against the model as published: a piece it has too, with the same settings, changes nothing.
    published = {(i, json.dumps(_eff(data, spec, {'slot': slot, 'id': i}), sort_keys=True)) for i in spec['original'] for slot in pieces[i]['slots']}
    picture = [pieces[e['id']]['picture'] for e in won if (e['id'], json.dumps(_eff(data, spec, e), sort_keys=True)) not in published]
    empty = [slot['id'] for slot in spec['slots'] if slot['required'] and not any(e['slot'] == slot['id'] for e in won)]
    return {'used': used, 'off': off, 'notes': sorted(({'id': i, 'code': c} for i, c in notes), key=lambda n: (n['id'], n['code'])),
            'sampler': sampler, 'compute': compute, 'picture': _strongest(read.PICTURES, picture),
            'empty': empty, 'payload': payload, 'spec': spec}


def resolve(data, stack, machine):
    """What a stack runs as on a machine, and what it is. The stack may come from elsewhere (saved on another computer, or
    pasted): what cannot be used is named in `off`, the places that must be filled are, and nothing in it raises."""
    got = _run(data, stack, machine)
    spec = got['spec']
    payload = got['payload']
    original = start(data, spec['id'], 'original', machine)
    state = 'untested'
    if got['empty']:
        state = 'cannot_run'
    elif original and _run(data, original, machine, True)['payload'] == payload:
        state = 'original'
    else:
        tiers = [r['when'].get('tier') for r in data['rows'] if r['when'].get('model') == spec['id']]
        for tier in tiers:
            known = start(data, spec['id'], tier, machine)
            if known and _run(data, known, machine, True)['payload'] == payload:
                state = 'recommended'
                break
    stack_id = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()[:12]
    return {'state': state, 'used': got['used'], 'off': got['off'], 'notes': got['notes'], 'sampler': got['sampler'],
            'compute': got['compute'], 'picture': got['picture'], 'stack_id': stack_id}


def rebuilds(data, before, after, machine):
    """The most a change from one stack to another builds anew, as the pieces say it: one of read.BINDS."""
    def parts(stack):
        # By place, not by pass: a second pass that comes or goes with the same pieces builds nothing.
        got = _run(data, stack, machine)
        found = set()
        for key, item in got['used'].items():
            entry = next((e for e in stack if e.get('id') == item['id']), {'slot': key.split('/')[0], 'id': item['id']})
            found.add((item['id'], key if key == item['id'] else key.split('/')[0], json.dumps(_eff(data, got['spec'], entry), sort_keys=True)))
        return found
    changed = [identity for identity, _, _ in parts(before) ^ parts(after)]
    return _strongest(read.BINDS, [data['pieces'][identity]['bind'] for identity in changed])


# ---- params -------------------------------------------------------------------------------------------------------

def check_params(data, piece_id, params, slot=None):
    """The problems with a set of params for a piece: unknown, type, range."""
    piece = data['pieces'].get(piece_id)
    if piece is None:
        return ['unknown']
    defs = {}
    for spec in data['specs'].values():
        for place in spec['slots']:
            if place['id'] in piece['slots'] and (slot is None or place['id'] == slot):
                defs.update(place['params'])
    defs.update(piece.get('params', {}))
    problems = []
    for name, value in params.items():
        said = defs.get(name)
        if said is None:
            problems.append('unknown')
            continue
        kind = said['type']
        if kind == 'bool':
            if type(value) is not bool:
                problems.append('type')
        elif kind == 'choice':
            if type(value) is bool or not isinstance(value, (int, float, str)):
                problems.append('type')
            elif value not in said['choices']:
                problems.append('range')
        elif type(value) is bool or not isinstance(value, int if kind == 'int' else (int, float)):
            problems.append('type')
        elif isinstance(value, float) and not math.isfinite(value) or not said['min'] <= value <= said['max']:
            problems.append('range')
    return problems
