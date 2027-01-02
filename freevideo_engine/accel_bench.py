"""The launcher's page for putting an acceleration stack together, without the page: what stands in it now, what may go in,
putting on, taking off, going back a step, and whole sets.

Which pieces go together is asked of schemes/resolve.py each time and answered here in its own codes. This file holds no rule
of its own and names no piece. Standard library and schemes only: no window, no torch, no files.

Nothing here is safe to call from two threads at once: launcher_accel.py keeps one worker for it.
"""
import copy
import json
import time

from .plugin_pieces import RULE
from .accel_known import for_references
from .schemes import read, resolve

SETS = ('light', 'fast', 'original')        # the ready-made ones: a tier of recommended.json, or the model as published
STEPS = 50                                  # how many steps back are kept
RUN = 1.                                    # seconds: changes of one setting closer together than this are one step
# What a video made here says it was made with (effort_forecast.timing_record); a piece in any other place is named as left out.
TIMED = ('model', 'precision', 'attention_global', 'attention_window', 'sampler', 'step_cache')
ATTENTION = {'attention_global', 'attention_window'}


# Why a piece of a stack cannot be used here, as hitches() says it: whoever shows it has words for every one of them. What is turned
# off by the person, and what stands behind another one in its place, is in nobody's way.
REASONS = ('card_50', 'machine', 'kernel', 'not_installed', 'not_offered', 'misplaced', 'against', 'lost_needs', 'needs', 'needed', 'params', 'second_steps', 'unknown', 'unreadable', 'plugin_off', 'plugin_stopped', 'plugin_removed', 'failed')
QUIET = ('off', 'covered')
SETTINGS = ('params', 'second_steps')       # the piece itself can be used: only how it is set cannot


def _same(one, other):
    return json.dumps(one, sort_keys=True) == json.dumps(other, sort_keys=True)


class Bench:
    """`machine`: as resolve takes it. `using`: the stack videos are made with, None for the recommended one.
    `seconds(plan)`: what a video takes here with a set (`plan`), or None. `missing(stack)`: {piece id: bytes to download}.
    `request(stack)`: what a video's request says for it (accel_page.as_request), None when none can be made. `lost(stack)`:
    whether a file it needs is gone and cannot be downloaded: until that is back, videos are made with `usual`, the ready-made one
    in its place; None: no other one takes its place."""

    def __init__(self, data, machine, using=None, seconds=None, missing=None, request=None, clock=time.monotonic, lost=None, usual=SETS[0]):
        self.usual = usual
        self.data, self.machine, self.lost = data, dict(machine), lost or (lambda stack: False)
        self.seconds, self.missing, self.request, self.clock = seconds, missing, request, clock
        # The video models, the one the recommended stacks are for first. A stack may be on any of them.
        rows = [row['when'].get('model') for row in data['rows']]
        planned = {piece['value']['spec'] for piece in data['pieces'].values() if 'model' in piece['slots'] and piece.get('state') == 'planned'}
        self.models = sorted((name for name, spec in data['specs'].items() if spec['kind'].startswith('video') and name not in planned),
                             key=lambda name: (rows.index(name) if name in rows else len(rows), name))
        self._resolved, self._starts, self._plans = {}, {}, {}
        self.using = copy.deepcopy(using) if using else self.ready_made(SETS[0])
        self.stack = copy.deepcopy(self.using)
        self.past, self.later, self.said, self._run = [], [], dict(serial=0, items=[]), None
        self.lands = None               # what a level makes of a stack after a change, where a page has levels
        self.origin = None              # whatever the one who puts stacks on says of where this one came from; it goes back with it

    def forget(self):
        """Pieces were added to the data: what was worked out without them is asked again."""
        for known in (self._resolved, self._starts, self._plans):
            known.clear()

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

    def made_with(self):
        """The stack videos are really made with: the one in use, or the recommended one while a file of that is gone."""
        return self.usual and self.lost(self.using) and self.ready_made(self.usual) or self.using

    def timed(self):
        """The stack the page's time is that of: its own, or what is made instead where that is the one in use."""
        return self.made_with() if self.lost(self.stack) and self.alike(self.stack, self.using) else self.stack

    def time(self):
        """estimate() for the page. A set that cannot be made now, and that nothing is made instead of, has no time."""
        stack = self.timed()
        return dict(seconds=None, left_out=[]) if self.lost(stack) else self.estimate(stack)

    def places(self, identity):
        """The slots a piece may stand in, in the model's order."""
        may = self.data['pieces'].get(identity, {}).get('slots', ())
        return [slot for slot in self.slots if slot in may]

    def groups(self):
        """Slots that take the same pieces belong together, such as the two places attention is worked out in."""
        found, slots = [], self.slots
        for slot in slots:
            if slot == RULE:        # a line beside the steps and no list of the page (Page._samplers)
                continue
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
        """Which weights an acceleration is made for is never told: to the person there is one model, and they only chose the acceleration."""
        kept = []
        for item in items:
            if item not in kept and not (item['code'] == 'replaced' and item['slot'] == 'model'):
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
            return self._with_what_is_here(got['stack']), [self._item('replaced', e['id'], entry['id'], e['slot']) for e in stack if e['slot'] in piece['slots']] \
                + [item for item in self._happened(got, entry['id']) if item['id'] != entry['id']], True
        if model := self._other_model(stack, entry['id']):
            stack, items, done = self._asked(stack, self._entry('model', model, None))
            if not done:
                return before, items, False
            # What is told: the models, the way of sampling this one takes the place of, and what the person had that cannot stay.
            # What only came with a model goes with it without a word.
            old = next((e['id'] for e in before if e['slot'] == 'sampler'), None)
            for place in entry['places']:
                got = resolve.fit(self.data, stack, dict({name: value for name, value in entry.items() if name != 'places'}, slot=place), self.machine)
                if got['notes']:
                    return before, [self._item(note, entry['id'], slot=place) for note in got['notes']], False
                stack = got['stack']
                items = items + self._happened(got, entry['id'])
            # What does not go with that model is told as not going with what was chosen.
            items = [dict(item, other=entry['id'], other_name=self.data['pieces'][entry['id']]['show']['name']) if item['code'] == 'went_along' else item for item in items]
            chose = {e['id'] for e in before if e['by'] == resolve.PERSON} - {old} - {e['id'] for e in stack}
            return stack, ([self._item('replaced', old, entry['id'], 'sampler')] if old else []) + [
                item for item in items if item['code'] == 'replaced' and item.get('slot') == 'model' or item['code'] == 'went_along' and item['id'] in chose], True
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

    def _with_what_is_here(self, stack):
        """The stack a model starts with. Where the acceleration in it would have to be downloaded and another one for this
        model is on this computer already, that one stands there: nobody asked for the first by name."""
        usual = next((entry for entry in stack if entry['slot'] == 'sampler'), None)
        if usual is None or usual['by'] == resolve.PERSON or not self.lacks([usual]):
            return stack
        spec = resolve.spec_of(self.data, stack)['id']
        for piece in sorted((piece for piece in self.data['pieces'].values() if piece['slots'] == ['sampler'] and piece.get('state') != 'planned'
                             and ('package' in piece or 'source' in piece) and 'code' in piece       # not one a person added
                             and spec in piece.get('fits', {}).get('model', ())), key=lambda piece: piece['code']):
            if not self.lacks([dict(id=piece['id'], slot='sampler')]):
                got = resolve.fit(self.data, stack, dict(id=piece['id'], slot='sampler'), self.machine)
                if not got['notes']:
                    return [dict(entry, by=usual['by']) if entry['slot'] == 'sampler' else entry for entry in got['stack']]
        return stack

    def _other_model(self, stack, identity):
        """The model a way of sampling comes with, where the stack has another one: they are put on together. None: it stands on
        this one, or this computer cannot use its model."""
        piece, spec = self.data['pieces'].get(identity, {}), resolve.spec_of(self.data, stack)
        fits = piece.get('fits', {}).get('model', ())
        if piece.get('slots') != ['sampler'] or not fits or spec['id'] in fits or piece.get('state') == 'planned':
            return None
        able = [other for other in self.data['pieces'].values() if 'model' in other['slots'] and other.get('state') != 'planned'
                and other.get('value', {}).get('spec') in fits and self.data['specs'][other['value']['spec']]['kind'] == spec['kind'] and resolve.usable(self.data, other['id'], self.machine) is None]
        return min(able, key=lambda other: other['code'])['id'] if able else None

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
        entry = self._entry(slot, identity, places, settings)
        stack, items, done = self._asked(self.stack, entry)
        if not done:
            return self._refuse(items)
        if (against := self._against(items, slot)) is not None:
            return self._refuse([dict(against, code='against')])
        if slot in ATTENTION:           # in one of its places only: which, and what the other one goes on with, is all there is to say
            may = self.places(identity)
            other = next((e['id'] for e in stack if e['slot'] in may and e['slot'] not in entry['places'] and e['id'] != identity), None)
            if other is not None:
                items = [self._item('placed', identity, other, entry['places'][0])] + [item for item in items if item['code'] != 'replaced']
        return self._step(stack, items)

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
        """The places where a stack has a piece the recommended one has not, and that the Create page's times say nothing about:
        those are of videos made with the recommended model and attention, whatever steps they are made with."""
        slots, usual = self.slots_of(stack), self._used(self.ready_made(SETS[0]))
        return {slot for slot, identity in self._used(stack) if slot in slots and slot not in ('sampler', 'step_cache') and (slot, identity) not in usual}

    def plan(self, stack):
        """What the time of a stack depends on: {sampler, step_cache, fast, request}."""
        key = json.dumps(stack, sort_keys=True)
        if key not in self._plans:
            if len(self._plans) > 256:
                self._plans.clear()
            got, used = self.resolved(stack), self._used(stack)
            quick = any(self.data['pieces'].get(identity, {}).get('download') == 'fast' for _, identity in used)
            cache = next((identity for slot, identity in used if slot == 'step_cache'), None)
            if any(note['id'] == cache and note['code'] == 'no_effect' for note in got['notes']):
                cache = None                # with so few steps it skips none: as fast as without it
            self._plans[key] = dict(sampler=got['sampler'], step_cache=cache and (self.data['pieces'][cache].get('brought') or {}).get('name', cache.split('/')[-1]), fast=quick,
                                    request=self._timed_request(stack))
        return self._plans[key]

    def _timed_request(self, stack):
        """The request of a stack without what changes no time: how the steps are taken."""
        asked = self.request(stack) if self.request else {}
        return {name: value for name, value in asked.items() if name != RULE} if asked and RULE in asked else asked

    def estimate(self, stack):
        """{seconds, left_out}. `left_out`: places where the stack has what no time is kept for; there is no figure then, as it
        would be another stack's."""
        slots, used = self.slots_of(stack), {slot for slot, _ in self._used(stack)}
        left = [name for name in slots if name in used and name not in TIMED and name != RULE]           # as many steps, each as long
        known = self.seconds is not None and self.resolved(stack)['state'] != 'cannot_run' and not left and self.plan(stack)['request'] is not None
        return dict(seconds=self.seconds(self.plan(stack)) if known else None, left_out=left)

    def _against(self, items, slot):
        """The way of sampling a piece of another kind would send away: that is for the person to change, in its own place."""
        return None if slot in ('sampler', 'model') else next((item for item in items if item['code'] == 'went_along'
                                                               and 'sampler' in self.data['pieces'][item['id']]['slots']), None)

    def look(self, slot, identity, places=None):
        """What putting a piece on would do: nothing is changed."""
        stack, items, done = self._asked(self.stack, self._entry(slot, identity, places))
        against = self._against(items, slot) if done else None
        if against is not None:
            stack, items, done = self.stack, [dict(against, code='against')], False
        if done and self.lands is not None:
            stack = self.lands(stack)       # what the level makes of it: the size of the first pass stays the level's
        then, delta = self.estimate(stack), self.gain(stack) if done else None
        load, held = self.lacks(stack), self.lacks(self.stack)
        return dict(can=done, why=None if done else items[0]['code'], against=against and against['name'], items=items if done else [], delta=delta, stack=stack, seconds=then['seconds'] if done else None,
                    left_out=then['left_out'], bytes=sum(size for key, size in load.items() if key not in held),
                    waits=resolve.rebuilds(self.data, self.made_with(), stack, self.machine) if done else None)

    def gain(self, stack):
        """Seconds a stack takes more than the time on the page, less than nothing when it is faster; None when that is not known."""
        now, then = self.time(), self.estimate(stack)
        if None in (now['seconds'], then['seconds']):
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

    def hitches(self, stack=None):
        """[{slot, id, name, why, other, other_id}]: what of a stack cannot be used here, each piece once, in the model's order. `why`: one
        of REASONS, the same word the lists have for it. `other`: what it cannot be used with. A row nobody can read has no id."""
        stack, order = self.stack if stack is None else stack, list(self.slots_of(self.stack if stack is None else stack))
        rows, off = [], [row for row in self.resolved(stack)['off'] if row['reason'] not in QUIET]
        for row in sorted(off, key=lambda row: order.index(row['slot']) if row['slot'] in order else len(order)):
            piece = self.data['pieces'].get(row['id'])
            if any(row['id'] == one['id'] for one in rows):
                continue
            why, other = row['reason'], None
            if piece is not None and why == resolve.usable(self.data, row['id'], self.machine):
                why = self.why_not(row['id'])
            elif why == 'lost_needs':
                other = self._beside(stack, row['id'])
                why = 'against' if other else why
            rows.append(dict(slot=row['slot'], id=row['id'], name=piece['show']['name'] if piece else None, why=why,
                             other=other and self.data['pieces'][other]['show']['name'], other_id=other))
        return rows

    def _beside(self, stack, identity):
        """The piece of a stack that this one cannot be used with, whichever of the two says so."""
        def barred(one):
            return {rule['slot'] for rule in self.data['pieces'].get(one, {}).get('excludes', ())}
        mine = {entry['slot'] for entry in stack if entry['id'] == identity}
        return next((entry['id'] for entry in stack if entry['id'] != identity and entry.get('on', True) and entry['id'] in self.data['pieces']
                     and (entry['slot'] in barred(identity) or mine & barred(entry['id']))), None)

    def unfilled(self, stack=None):
        """A place of a stack that has to be filled and has nothing this computer can use; None: there is none. Of several, the one for
        which there is nothing at all here: a whole stack that could not be made is empty in every place because of that one."""
        stack = self.stack if stack is None else stack
        used, spec = {slot for slot, _ in self._used(stack)}, resolve.spec_of(self.data, stack)
        left = [slot['id'] for slot in spec['slots'] if slot['required'] and slot['id'] not in used]
        return next((slot for slot in left if not any(self.why_not(identity) is None and resolve._stands(self.data, spec, slot, identity) for identity in self.data['pieces'])),
                    left[0] if left else None)

    def mended(self, usual):
        """(the stack with every piece that cannot be used here changed for one of its kind that can, what was done), or None where that
        cannot be: then only the stack as it was made helps. Nothing else of it is touched. `usual`: the level as it was made,
        whose piece is taken first; what has to be downloaded is taken last."""
        stack, unread = resolve._entries(self.stack)
        items = [self._item('taken', None) for _ in unread]
        for _ in range(len(stack) + 1):
            found = self.hitches(stack)
            if not found:
                return (stack, items) if items and self.unfilled(stack) is None else None
            row, at = found[0], len(found)
            made = next((made for made in self._instead(stack, row, usual) if len(self.hitches(made[0])) < at), None)
            if made is None:
                return None
            stack, items = made[0], items + [made[1]]
        return None

    def _instead(self, stack, row, usual):
        """The stacks that could stand for one with a piece that cannot be used, the best first, each with what is said of it."""
        identity, slots = row['id'], [entry['slot'] for entry in stack if entry['id'] == row['id']]
        if row['why'] in SETTINGS:
            yield [{name: value for name, value in entry.items() if name != 'params'} if entry['id'] == identity else entry for entry in stack], self._item('set_back', identity)
        places, kept = self.slots_of(stack), [entry for entry in stack if entry['id'] != identity]
        if row['why'] not in SETTINGS and any(places.get(slot, {}).get('required') for slot in slots):
            spec, first = resolve.spec_of(self.data, stack), {entry['id']: entry for entry in usual if entry['slot'] in slots}
            order = [name for slot in slots for name in places.get(slot, {}).get('fallback', ())]
            able = [name for name in dict.fromkeys([*first, *order, *sorted((name for name, piece in self.data['pieces'].items() if not name.startswith(read.USER)),
                                                                            key=lambda name: self.data['pieces'][name].get('code', 999))])
                    if name != identity and self.why_not(name) is None and all(resolve._stands(self.data, spec, slot, name) for slot in slots)]
            for name in sorted(able, key=lambda name: bool(self.lacks([dict(id=name, slot=slots[0])]))):
                settings = {key: copy.deepcopy(first[name][key]) for key in ('params', 'where') if name in first and key in first[name]}
                yield [dict(settings, slot=entry['slot'], id=name, by=resolve.PERSON) if entry['id'] == identity else entry for entry in stack], self._item('mended', identity, name, slots[0])
        elif not any(places.get(slot, {}).get('required') for slot in slots):
            ours = [dict(copy.deepcopy(entry), by=resolve.PERSON) for entry in usual if entry['slot'] in slots and entry['id'] != identity and self.why_not(entry['id']) is None]
            if ours and not any(entry['slot'] in slots for entry in kept):
                yield kept + ours, self._item('mended', identity, ours[0]['id'], slots[0])
            yield kept, self._item('taken', identity)

    def mend(self, usual):
        made = self.mended(usual)
        if made is None:
            return False
        return self._step(made[0], made[1] if len(made[1]) == 1 else [dict(code='mended_all', n=len(made[1]))])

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

    def options(self, slot, planned=False, places=None):
        """Every piece that may stand in a slot. Planned ones only when asked for, and the one that is on whatever it is: what the page
        says of it is said of a piece one can see. `places`: as put() would be told."""
        found, usual = [], {entry['id'] for entry in self.ready_made(SETS[0])}
        # What is made instead of the set in use was not chosen, and nothing is made with what is still to be downloaded:
        # neither is called in use (layers() too).
        made = set() if self.lost(self.using) else {entry['id'] for entry in self.made_with()} - set(self.lacks(self.using))
        for identity, piece in self.data['pieces'].items():
            if slot not in piece['slots'] or piece.get('state') == 'planned' and not planned and not self._here(identity):
                continue
            after = self.data['pieces'].get(piece.get('followed_by'), dict(state='planned'))
            if after.get('state') != 'planned' and not self._here(identity):
                continue            # the maker's newer one is there: one card, not two of one name
            got = self.look(slot, identity, places)
            if got['why'] == 'misplaced' and not self._here(identity):
                continue            # for another model: not a choice
            here, other = self._here(identity), self._other_model(self.stack, identity)
            found.append(dict(id=identity, own=identity.startswith(read.USER), name=piece['show']['name'], line=piece['show']['line'], picture=piece['picture'],
                              steps=piece.get('params', {}).get('steps', {}).get('default'), with_model=other and self.data['pieces'][other]['show']['name'], recommended=identity in usual, used=identity in made,
                              here=[entry['slot'] for entry in here], places=self.places(identity), can=got['can'],
                              why='not_offered' if got['why'] == 'not_installed' and piece.get('installed_not_offered') else got['why'],
                              against=got['against'], delta=got['delta'], seconds=got['seconds'], stack=got['stack'], goes=self.goes(got['stack']) if got['can'] else [], left_out=got['left_out'], bytes=got['bytes'], waits=got['waits'],
                              instead=next((item['instead'] for item in got['items'] if item.get('instead')), None), **self._not_for(piece)))
        if slot == 'sampler':           # whichever model is on: what comes with the program's own files, the makers' in the order of their list, the others
            order = self.data.get('order', [])
            return sorted(found, key=lambda row: (0 if row['id'] not in order and 'package' in self.data['pieces'][row['id']] else 1 if row['id'] in order else 2,
                                                  order.index(row['id']) if row['id'] in order else self.data['pieces'][row['id']].get('code', 999), row['name']))
        order = self.slots[slot]['fallback']
        return sorted(found, key=lambda row: (order.index(row['id']) if row['id'] in order else len(order),
                                              self.data['pieces'][row['id']].get('code', 999), row['name']))

    def goes(self, stack):
        """What the pyramid will say with this stack: known before anybody presses, so that a press needs no answer to show it."""
        rows, slots = [], self.slots_of(stack)         # the places there are with this one: another model has others
        for found in self.together_in_order(stack):
            piece = self.data['pieces'].get(found['id'])
            rows.append(dict(id=found['id'], name=piece['show']['name'] if piece else None, slots=found['slots'], places=[slot for slot in slots if slot in (piece['slots'] if piece else ())],
                             params=[dict(name=row['name'], value=row['value']) for row in self._params(found['entry'])]))
        return rows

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

    def layers(self, stack=None, load=None):
        """A stack as the page draws it, in the model's order. `load`: what is to be downloaded, where it is known already."""
        stack = self.stack if stack is None else stack
        got, load = self.resolved(stack), self.lacks(stack) if load is None else load
        off = {(row['slot'], row['id']): row['reason'] for row in got['off']}
        slots = self.slots_of(stack)
        rows = []
        # What is made instead of the set in use was not chosen: on another set its pieces are not called in use.
        instead = self.lost(self.using) and not self.alike(stack, self.using)
        used = {} if instead else {(entry['slot'], entry['id']): self._values(entry) for entry in self.made_with()}
        for found in self.together_in_order(stack):
            entry = found['entry']
            piece = self.data['pieces'].get(entry['id'])
            show = piece['show'] if piece else dict(name=None, line=None)
            rows.append(dict(
                slots=found['slots'], id=entry['id'], name=show['name'], line=show['line'], by=entry['by'],
                places=self.places(entry['id']), on=entry.get('on', True), params=self._params(entry),
                used=not load.get(entry['id']) and all(used.get((slot, entry['id'])) == self._values(entry) for slot in found['slots']),
                required=slots.get(entry['slot'], {}).get('required', False),
                notes=[note['code'] for note in got['notes'] if note['id'] == entry['id']],
                off=off.get((entry['slot'], entry['id'])), bytes=load.get(entry['id'], 0), **self._not_for(piece)))
        for row in rows:
            # The last one in a place that must be filled stays; where another of the stack can take over, it may go.
            row['removable'] = not row.pop('required') or any(
                other is not row and set(row['slots']) <= set(other['places']) for other in rows)
        return rows

    @staticmethod
    def _not_for(piece):
        """{references: False} for a piece that is not made for requests with references, for the page to say; else nothing."""
        return {} if piece is None or for_references(piece) else dict(references=False)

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
        bad = self.hitches()
        return dict(state=got['state'], picture=got['picture'], layers=self.layers(), groups=self.groups(), sets=self.sets(),
                    estimate=self.time(), can_undo=bool(self.past), can_redo=bool(self.later), said=self.said,
                    same=self.alike(self.stack, self.using), bytes=sum(self.lacks(self.stack).values()),
                    waits=resolve.rebuilds(self.data, self.made_with(), self.stack, self.machine),
                    cannot=bad[0]['why'] if bad else 'empty' if got['state'] == 'cannot_run' else None, hitches=bad)
