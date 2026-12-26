"""The launcher's page for putting an acceleration stack together, without the page: what stands in it now, what may go in,
putting on, taking off, going back a step, and whole sets.

Which pieces go together is asked of schemes/resolve.py each time and answered here in its own codes. This file holds no rule
of its own and names no piece. Standard library and schemes only: no window, no torch, no files.

Nothing here is safe to call from two threads at once: launcher_accel.py keeps one worker for it.
"""
import copy
import json
import time

from .schemes import read, resolve

SETS = ('light', 'fast', 'original')        # the ready-made ones: a tier of recommended.json, or the model as published
STEPS = 50                                  # how many steps back are kept
RUN = 1.                                    # seconds: changes of one setting closer together than this are one step
TIMED = ('sampler', 'step_cache')      # what the estimate knows about; anything else is named as left out
ATTENTION = {'attention_global', 'attention_window'}
SECOND = 3                                  # the steps of a second pass the estimate counts, whatever a set has (see estimate)


def counted(order, machine):
    """The attention the estimate counts on, of the engine's order for a place: what capabilities._admit plans with, whether or
    not this computer has it. The data-centre Blackwell cards have no kernel of the first one, and it counts the second."""
    return next(iter(order[1:] if machine.get('arch') == 'blackwell-datacenter' else order), None)


def _same(one, other):
    return json.dumps(one, sort_keys=True) == json.dumps(other, sort_keys=True)


class Bench:
    """`machine`: as resolve takes it. `using`: the stack videos are made with, None for the recommended one.
    `seconds(plan)`: the estimate for {sampler, step_cache, fast}, or None. `missing(stack)`: {piece id: bytes to download}."""

    def __init__(self, data, machine, using=None, seconds=None, missing=None, clock=time.monotonic):
        self.data, self.machine = data, dict(machine)
        self.seconds, self.missing, self.clock = seconds, missing, clock
        # The video models, the one the recommended stacks are for first. A stack may be on any of them.
        rows = [row['when'].get('model') for row in data['rows']]
        planned = {piece['value']['spec'] for piece in data['pieces'].values() if 'model' in piece['slots'] and piece.get('state') == 'planned'}
        self.models = sorted((name for name, spec in data['specs'].items() if spec['kind'].startswith('video') and name not in planned),
                             key=lambda name: (rows.index(name) if name in rows else len(rows), name))
        self._resolved, self._starts = {}, {}
        self.using = copy.deepcopy(using) if using else self.ready_made(SETS[0])
        self.stack = copy.deepcopy(self.using)
        self.past, self.later, self.said, self._run = [], [], dict(serial=0, items=[]), None
        self.origin = None              # whatever the one who puts stacks on says of where this one came from; it goes back with it

    def forget(self):
        """Pieces were added to the data: what was worked out without them is asked again."""
        self._resolved.clear()
        self._starts.clear()

    # ---- asking the engine -------------------------------------------------------------------------------------
    def ready_made(self, name):
        if name not in self._starts:
            has = [model for model in self.models if name == 'original'
                   or any(row['when'].get('model') == model and row['when'].get('tier') == name for row in self.data['rows'])]
            self._starts[name] = next((stack for model in has if (stack := resolve.start(self.data, model, name, self.machine))), [])
        return copy.deepcopy(self._starts[name])

    def slots_of(self, stack):
        return {slot['id']: slot for slot in resolve.spec_of(self.data, stack)['slots']}

    @property
    def slots(self):
        return self.slots_of(self.stack)

    def resolved(self, stack):
        key = json.dumps(stack, sort_keys=True)
        if key not in self._resolved:
            if len(self._resolved) > 256:
                self._resolved.clear()
            self._resolved[key] = resolve.resolve(self.data, stack, self.machine)
        return self._resolved[key]

    def alike(self, one, other):
        """Whether two stacks make the same video: what they run as decides, not how they are written down."""
        return self.resolved(one)['stack_id'] == self.resolved(other)['stack_id']

    def places(self, identity):
        """The slots a piece may stand in, in the model's order."""
        may = self.data['pieces'].get(identity, {}).get('slots', ())
        return [slot for slot in self.slots if slot in may]

    def groups(self):
        """Slots that take the same pieces belong together, such as the two places attention is worked out in."""
        found, slots = [], self.slots
        for slot in slots:
            pieces = {i for i, piece in self.data['pieces'].items() if slot in piece['slots'] and piece.get('state') != 'planned'}
            group = next((group for group in found if group['pieces'] & pieces), None)
            if group is None:
                found.append(dict(slots=[slot], pieces=pieces))
            else:
                group['slots'].append(slot)
                group['pieces'] |= pieces
        return [dict(slots=group['slots'], many=any(slots[s]['many'] for s in group['slots']),
                     required=any(slots[s]['required'] for s in group['slots']),
                     empty=not any(entry['slot'] in group['slots'] for entry in self.stack))
                for group in found if group['pieces'] or any(entry['slot'] in group['slots'] for entry in self.stack)]

    # ---- one change --------------------------------------------------------------------------------------------
    def _item(self, code, identity, other=None, slot=None, why=None):
        def name(i):
            return self.data['pieces'][i]['show']['name'] if i in self.data['pieces'] else None
        return dict(code=code, id=identity, name=name(identity), other=other, other_name=name(other), slot=slot, why=why)

    def _say(self, items):
        kept = []
        for item in items:
            if item not in kept:
                kept.append(item)
        self.said = dict(serial=self.said['serial'] + 1, items=kept)

    def _asked(self, stack, entry):
        """(the stack with `entry` in all its places, what happened by itself, or the reasons it cannot be)."""
        before, items = stack, []
        piece = self.data['pieces'].get(entry['id'], {})
        if piece.get('value', {}).get('spec') in self.models and not self._here(entry['id']):
            got = resolve.rebase(self.data, stack, entry['id'], SETS[0], self.machine)
            if got['notes']:
                return before, [self._item(note, entry['id']) for note in got['notes']], False
            return got['stack'], [self._item('replaced', e['id'], entry['id'], e['slot']) for e in stack if e['slot'] in piece['slots']] \
                + [item for item in self._happened(got, entry['id']) if item['id'] != entry['id']], True
        for place in entry['places']:
            one = {name: value for name, value in entry.items() if name != 'places'}
            got = resolve.fit(self.data, stack, dict(one, slot=place), self.machine)
            if got['notes']:
                return before, [self._item(note, entry['id'], slot=place) for note in got['notes']], False
            stack = got['stack']
            items += self._happened(got, entry['id'])
        self._settings(before, stack, items)
        items = self._replaced(before, stack, entry['id'], items) + items
        return stack, items, True

    def _happened(self, got, cause):
        # A setting of a piece that only changed is told apart from a piece that left, and one that left for another of its kind is one
        # change, not two.
        left, came, items = [row for row in got['taken_off'] if row['reason'] != 'params'], list(got['brought']), []
        for row in left:
            new = next((i for i in came if i != row['id'] and set(self.places(i)) & set(self.places(row['id']))), None)
            if new is not None:
                came.remove(new)
            items.append(dict(self._item('went_along', row['id'], cause, why=row['reason']), instead=new and self.data['pieces'][new]['show']['name']))
        return ([self._item('came_along', identity, cause) for identity in came] + items
                + [self._item('changed', row['id'], cause, why='params') for row in got['taken_off'] if row['reason'] == 'params'])

    def _settings(self, before, after, items):
        """Beside a piece whose settings changed by themselves: what they are now."""
        def values(stack, identity):
            return next((self._values(entry) for entry in stack if entry['id'] == identity), {})
        for item in items:
            if item['code'] == 'changed':
                old = values(before, item['id'])
                item['now'] = {name: value for name, value in values(after, item['id']).items() if old.get(name) != value}

    def _replaced(self, before, after, cause, told):
        gone = {entry['id'] for entry in before} - {entry['id'] for entry in after} - {item['id'] for item in told}
        return [self._item('replaced', row['id'], cause, row['slots'][0]) for row in self.together(before) if row['id'] in gone]

    def _step(self, stack, items, run=None, **origin):
        """Take a changed stack as the next step. `run`: names a change that goes on with the one before it.
        `origin`: where this one came from, when that is not where the last one did."""
        now = self.clock()
        if not _same(stack, self.stack):
            goes_on = run is not None and self._run is not None and self._run[0] == run and now - self._run[1] <= RUN
            if not goes_on:
                self.past = (self.past + [(self.stack, self.origin)])[-STEPS:]
            self.later, self.stack = [], stack
        self.origin = origin.get('origin', self.origin)
        self._run = (run, now) if run is not None else None
        self._say(items)
        return True

    def tell(self, code, **more):
        """Something that could not be done and is not about a piece."""
        self._say([dict(code=code, refused=True, **more)])

    def _refuse(self, items):
        self._run = None
        self._say([dict(item, refused=True) for item in items])
        return False

    def _here(self, identity, slot=None):
        return [entry for entry in self.stack if entry['id'] == identity and slot in (None, entry['slot'])]

    def _entry(self, slot, identity, places, settings=None):
        may = self.places(identity)
        chosen = [place for place in may if place in (places or may)] if slot in may else [slot]
        old = next(iter(self._here(identity)), {})
        kept = {name: copy.deepcopy(old[name]) for name in ('params', 'where', 'on') if name in old}
        return dict(kept, **(settings or {}), id=identity, places=chosen)

    def put(self, slot, identity, places=None, settings=None):
        """Put a piece on. `places`: some of the slots it may stand in; all of them when nothing is said. `settings`: its params,
        where and on, when it comes from another stack."""
        stack, items, done = self._asked(self.stack, self._entry(slot, identity, places, settings))
        return self._step(stack, items) if done else self._refuse(items)

    def put_all(self, pairs):
        """Several (slot, piece) put on as one step, or none of them."""
        stack, items = self.stack, []
        for slot, identity in pairs:
            stack, told, done = self._asked(stack, self._entry(slot, identity, None))
            if not done:
                return self._refuse(told)
            items += [item for item in told if item not in items]
        return self._step(stack, items)

    def take(self, slot, identity):
        """Take a piece off, from every place it stands in. Where one must stand, another of the stack takes over."""
        stack, items = self.stack, []
        here = self._here(identity)
        if not here:
            return self._refuse([self._item('absent', identity, slot=slot)])
        for entry in here:
            got = resolve.unfit(self.data, stack, entry['slot'], identity, self.machine)
            if got['notes'] == ['required']:
                other = next((e for e in stack if e['id'] != identity and entry['slot'] in self.places(e['id'])), None)
                if other is None:
                    return self._refuse([self._item('required', identity, slot=entry['slot'])])
                got = resolve.fit(self.data, stack, dict(other, slot=entry['slot']), self.machine)
            if got['notes']:
                return self._refuse([self._item(note, identity, slot=entry['slot']) for note in got['notes']])
            stack = got['stack']
            items += self._happened(got, identity)
        self._settings(self.stack, stack, items)
        return self._step(stack, [self._item('taken', identity)] + items)

    def tune(self, slot, identity, name, value):
        """Set one setting of a piece that is on."""
        return self.adjust(slot, identity, {name: value})

    def adjust(self, slot, identity, values):
        """Set several settings of a piece that is on, as one step."""
        here = self._here(identity)
        if not here:
            return self._refuse([self._item('absent', identity, slot=slot)])
        values = {name: value if type(value) is not float else int(value) if value.is_integer() else round(value, 4)
                  for name, value in values.items()}                            # a page's numbers are all fractions
        entry = dict(copy.deepcopy(here[0]), places=[e['slot'] for e in here])
        entry['params'] = dict(entry.get('params', {}), **values)
        if resolve.check_params(self.data, identity, values, slot):
            return self._refuse([self._item('params', identity, slot=slot)])
        stack, items, done = self._asked(self.stack, entry)
        return self._step(stack, items, ('tune', identity, *sorted(values))) if done else self._refuse(items)

    def wear(self, stack, **origin):
        """Put a whole stack on: a set, or one read from a code. What this computer cannot use stays in it and says so."""
        return self._step(copy.deepcopy(list(stack)), [], **origin)

    def undo(self):
        return self._walk(self.past, self.later)

    def redo(self):
        return self._walk(self.later, self.past)

    def _walk(self, source, target):
        if not source:
            return False
        target.append((self.stack, self.origin))
        (self.stack, self.origin), self._run = source.pop(), None
        self._say([])
        return True

    # ---- what the page shows -----------------------------------------------------------------------------------
    def _used(self, stack):
        """[(slot, piece)] of what a stack runs with, one for each pass."""
        return [(key if key in self.data['pieces'] else key.split('/')[0], item['id']) for key, item in self.resolved(stack)['used'].items()]

    def unlike(self, stack):
        """The places where a stack has a piece the recommended one has not, and that was never timed: no time that is known says
        anything about its videos, whatever steps they are made with."""
        slots, usual = self.slots_of(stack), self._used(self.ready_made(SETS[0]))
        return {slot for slot, identity in self._used(stack) if slot in slots and slot not in TIMED and (slot, identity) not in usual}

    def plan(self, stack):
        """What the time of a stack depends on: {sampler, step_cache, fast}."""
        got, used = self.resolved(stack), self._used(stack)
        quick = any(self.data['pieces'].get(identity, {}).get('download') == 'fast' for _, identity in used)
        cache = next((identity for slot, identity in used if slot == 'step_cache'), None)
        if any(note['id'] == cache and note['code'] == 'no_effect' for note in got['notes']):
            cache = None                # with so few steps it skips none: as fast as without it
        return dict(sampler=got['sampler'], step_cache=cache.split('/')[-1] if cache else None, fast=quick)

    def estimate(self, stack):
        """{seconds, left_out}. `left_out`: places where the stack has what the estimate does not know about; the figure is then
        not this stack's own, and no difference may be drawn from it."""
        got, used, slots, left = self.resolved(stack), self._used(stack), self.slots_of(stack), self.unlike(stack)
        # Every figure there is was measured on one model and with one attention: another model, or another attention, has none
        # of its own yet, also where this computer takes another by itself because it has not got that one.
        left |= {slot for slot, identity in used if slot in ATTENTION and identity != counted(slots[slot]['fallback'], self.machine)}
        other = any('spec' in self.data['pieces'][identity].get('value', {}) for slot, identity in used if slot in left)
        # Only until capabilities.request_seconds takes the steps of the second pass: these lines and SECOND go then, and
        # accel_page hands it the set's.
        uncounted = got['sampler'].get('two_pass') and got['sampler'].get('refine_steps', SECOND) != SECOND
        if uncounted:
            left.add('sampler')
        known = self.seconds is not None and got['state'] != 'cannot_run' and not other and not left & ATTENTION and not uncounted
        return dict(seconds=self.seconds(self.plan(stack)) if known else None, left_out=[name for name in slots if name in left])

    def look(self, slot, identity, places=None):
        """What putting a piece on would do: nothing is changed."""
        stack, items, done = self._asked(self.stack, self._entry(slot, identity, places))
        then, delta = self.estimate(stack), self.gain(stack) if done else None
        load, held = self.lacks(stack), self.lacks(self.stack)
        return dict(can=done, why=None if done else items[0]['code'], items=items if done else [], delta=delta,
                    left_out=then['left_out'], bytes=sum(size for key, size in load.items() if key not in held),
                    waits=resolve.rebuilds(self.data, self.using, stack, self.machine) if done else None)

    def gain(self, stack):
        """Seconds a stack takes more than the one on the page, less than nothing when it is faster; None when that is not known."""
        now, then = self.estimate(self.stack), self.estimate(stack)
        if None in (now['seconds'], then['seconds']) or now['left_out'] or then['left_out']:
            return None
        return then['seconds'] - now['seconds']

    # ---- another stack, piece by piece -------------------------------------------------------------------------
    def why_not(self, identity):
        """None, or why a piece cannot be used here. What only one kind of card can do says so, also before it can be installed."""
        why = resolve.usable(self.data, identity, self.machine)
        need = self.data['pieces'].get(identity, {}).get('needs_machine', {}).get('arch')
        if why in ('machine', 'planned') and need == ['blackwell-rtx'] and self.machine.get('arch') not in need:
            return 'card_50'
        return 'not_offered' if why == 'planned' else why

    @staticmethod
    def _is_same(one, other):
        # Here in both places and there only in one of them: it is the piece in the other place that differs.
        return one['id'] == other['id'] and set(one['slots']) <= set(other['slots']) and one['on'] == other['on'] \
            and {p['name']: p['value'] for p in one['params']} == {p['name']: p['value'] for p in other['params']}

    def apart(self, stack):
        """(rows, same): what another stack has that this one has not, as layers() says it, with `can`, `why`, `gone`, `delta` and
        `bytes` of each piece on its own; and the names of what is the same in both. `gone`: a piece only this one has."""
        mine, theirs, held = self.layers(), self.layers(stack), self.lacks(self.stack)
        rows, same = [], [row['name'] for row in theirs if any(self._is_same(row, own) for own in mine)]
        for index, row in enumerate(theirs):
            if any(self._is_same(row, own) for own in mine):
                continue
            why = self.why_not(row['id'])
            alone = self.join(stack, [(index, True)]) if why is None else self.stack
            rows.append(dict(row, index=index, gone=False, can=why is None, why=why, delta=self.gain(alone) if why is None else None,
                             bytes=0 if row['id'] in held else row['bytes']))
        taken = {slot for row in theirs for slot in row['slots']}
        for at, row in enumerate(mine):
            if row['removable'] and not taken & set(row['slots']):
                index = len(theirs) + at
                rows.append(dict(row, index=index, gone=True, can=True, why=None, delta=self.gain(self.join(stack, [(index, True)])), bytes=0))
        return rows, same

    def join(self, stack, wishes, said=None):
        """This stack with some rows of apart() in it. `wishes`: [(index, whether it is ticked)], the last one said last: where two
        cannot be used together, that one stays."""
        theirs, mine, made = self.together_in_order(stack), self.together_in_order(self.stack), self.stack
        for index, on in wishes:
            if on and index >= len(theirs):
                row = mine[index - len(theirs)]
                for slot in row['slots']:
                    got = resolve.unfit(self.data, made, slot, row['id'], self.machine)
                    made = made if got['notes'] else got['stack']
        for index, on in wishes:
            own = index >= len(theirs)
            if on is own:
                continue                # one of its own that goes, or one of the other's that stays out
            row = mine[index - len(theirs)] if own else theirs[index]
            if own and any(entry['id'] == row['id'] for entry in made):
                continue
            made, items, _ = self._asked(made, dict(row['settings'], id=row['id'], places=row['slots']))
            if said is not None:
                said += [item for item in items if item['code'] != 'replaced']
        return made

    def worn_of(self, rows, made):
        """The numbers of the rows of apart() that are so in a stack join() made."""
        there = self.layers(made)
        return {row['index'] for row in rows if any(self._is_same(row, one) for one in there) is not row['gone']}

    def options(self, slot, planned=False):
        """Every piece that may stand in a slot. Planned ones only when asked for."""
        found = []
        for identity, piece in self.data['pieces'].items():
            if slot not in piece['slots'] or piece.get('state') == 'planned' and not planned:
                continue
            got = self.look(slot, identity)
            if got['why'] == 'misplaced':
                continue            # for another model: not a choice
            here = self._here(identity)
            found.append(dict(id=identity, own='source' in piece, name=piece['show']['name'], line=piece['show']['line'], picture=piece['picture'],
                              here=[entry['slot'] for entry in here], places=self.places(identity), can=got['can'],
                              why='not_offered' if got['why'] == 'not_installed' and piece.get('installed_not_offered') else got['why'],
                              delta=got['delta'], left_out=got['left_out'], bytes=got['bytes'], waits=got['waits'],
                              instead=next((item['instead'] for item in got['items'] if item.get('instead')), None)))
        order = self.slots[slot]['fallback']
        return sorted(found, key=lambda row: (order.index(row['id']) if row['id'] in order else len(order),
                                              self.data['pieces'][row['id']].get('code', 999), row['name']))

    def lacks(self, stack):
        return dict(self.missing(stack)) if self.missing is not None else {}

    @staticmethod
    def together(stack):
        """[{id, slots, settings, entry}]: a piece in two places is one row when it is the same in both."""
        rows = []
        for entry in stack:
            settings = {name: value for name, value in entry.items() if name not in ('slot', 'by', 'id')}
            twin = next((row for row in rows if row['id'] == entry['id'] and row['settings'] == settings), None)
            if twin is None:
                rows.append(dict(id=entry['id'], slots=[entry['slot']], settings=settings, entry=entry))
            else:
                twin['slots'].append(entry['slot'])
        return rows

    def together_in_order(self, stack):
        order = list(self.slots_of(stack))
        return self.together(sorted(stack, key=lambda entry: order.index(entry['slot']) if entry['slot'] in order else len(order)))

    def layers(self, stack=None):
        """A stack as the page draws it, in the model's order."""
        stack = self.stack if stack is None else stack
        got, load = self.resolved(stack), self.lacks(stack)
        off = {(row['slot'], row['id']): row['reason'] for row in got['off']}
        slots = self.slots_of(stack)
        rows = []
        used = {(entry['slot'], entry['id']): self._values(entry) for entry in self.using}
        for found in self.together_in_order(stack):
            entry = found['entry']
            piece = self.data['pieces'].get(entry['id'])
            show = piece['show'] if piece else dict(name=None, line=None)
            rows.append(dict(
                slots=found['slots'], id=entry['id'], name=show['name'], line=show['line'], by=entry['by'],
                places=self.places(entry['id']), on=entry.get('on', True), params=self._params(entry),
                used=all(used.get((slot, entry['id'])) == self._values(entry) for slot in found['slots']),
                required=slots.get(entry['slot'], {}).get('required', False),
                notes=[note['code'] for note in got['notes'] if note['id'] == entry['id']],
                off=off.get((entry['slot'], entry['id'])), bytes=load.get(entry['id'], 0)))
        for row in rows:
            # The last one in a place that must be filled stays; where another of the stack can take over, it may go.
            row['removable'] = not row.pop('required') or any(
                other is not row and set(row['slots']) <= set(other['places']) for other in rows)
        return rows

    def _values(self, entry):
        return {row['name']: row['value'] for row in self._params(entry)}

    def _params(self, entry):
        piece = self.data['pieces'].get(entry['id'], {})
        said = {name: rule for spec in self.data['specs'].values() for slot in spec['slots'] if slot['id'] == entry['slot']
                for name, rule in slot['params'].items()}
        said.update(piece.get('params', {}))
        own = entry.get('params', {})
        return [dict({name: rule[name] for name in ('type', 'step', 'choices', 'ready') if name in rule}, name=key,
                     min=rule.get('ui_min', rule.get('min')), max=rule.get('ui_max', rule.get('max')),
                     value=own.get(key, rule.get('default'))) for key, rule in said.items()]

    def sets(self):
        """The ready-made sets: [{id, current, can, why, lacks, estimate}]."""
        rows = []
        for name in SETS:
            stack = self.ready_made(name)
            rows.append(dict(id=name, own=False, can=bool(stack), **(dict(why=None, lacks=None) if stack else self._why_not(name)),
                             current=bool(stack) and self.alike(stack, self.stack), estimate=self.estimate(stack) if stack else None))
        return rows

    def _why_not(self, name):
        """{why, lacks}: why a ready-made set cannot be had here, as the engine says it of the first piece missing, and its name."""
        lists = [[i] for i in self.data['specs'][self.models[0]]['original']] if name == 'original' else [
            ids for row in self.data['rows'] if row['when'].get('model') in self.models and row['when'].get('tier') == name
            for ids in row['stack'].values()]
        for ids in lists:
            said = [resolve.usable(self.data, identity, self.machine) for identity in ids]
            if said and None not in said:
                return dict(why=said[0], lacks=self.data['pieces'][ids[0]]['show']['name'])
        return dict(why='needs', lacks=None)

    def view(self):
        got = self.resolved(self.stack)
        bad = [row['reason'] for row in got['off'] if row['reason'] != 'off']
        return dict(state=got['state'], picture=got['picture'], layers=self.layers(), groups=self.groups(), sets=self.sets(),
                    estimate=self.estimate(self.stack), can_undo=bool(self.past), can_redo=bool(self.later), said=self.said,
                    same=self.alike(self.stack, self.using), bytes=sum(self.lacks(self.stack).values()),
                    waits=resolve.rebuilds(self.data, self.using, self.stack, self.machine),
                    cannot='empty' if got['state'] == 'cannot_run' else bad[0] if bad else None)
