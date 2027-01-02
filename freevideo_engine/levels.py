"""The quality levels: the five there are, with what a person changed in them, and those they saved. One list for Create, the
canvas, the editor, the assistant and the launcher, kept in the acceleration page's file (accel_sets): a saved level is a set of
that page, `levels` holds what is changed of the five and nothing else of them, so that what was not changed follows ours: the
fields in `values`, and in `rest` the other places of the stack, such as its precision, as the acceleration page put them on.

A level is shown as five fields: `acceleration` (a row of level_choices), `first` and `second` pass steps (0: no second pass),
`size` of the first pass (the factor it is made larger by; None without a second pass) and `cache`. Whatever else a saved set
holds, such as its attention, stays in it. What can be chosen together is level_choices' to say, what a stack runs as is the
engine's (schemes/resolve): nothing of either is written down here.

Under /freevideo/levels, for this computer's page and the devices the user let in:
- GET    ''               {rev, levels: [{id, own, name, values, default, before, changed, usable, why, stopped, request, more, at}],
                          unsaved, most, unread?, unknown?}; `unread`: the file is held just now, and these are the five as we made them;
                          `unknown`: it is not known yet what computer this is, so all of them are taken to be usable: ask again,
                          and do not keep it. `why`: 'removed', 'this_computer' or 'not_here' (Levels._lacks); `missing`:
                          [{kind, id, name, bytes, can, state}], what cannot be used, or what a usable one has to download
                          (POST /freevideo/accel/v1/again). `rev` is another whenever anything else in `levels` is
- POST   ''               {name, from?, changes?}: a new one, made of another (or of the set in use that was never saved: 'using')
- PATCH  /{id}            {changes: {field: value}} or {name}: only what is named changes, whoever changed something else meanwhile
Fields go together, so a change may move others: the answer to a change, or to a new one made of a level with changes, then has
`also_changed`, {field: {from, to}}, for each field that was not named and is another now. Another acceleration keeps the second pass; for one pass, say `second: 0`.
- DELETE /{id}            a saved one goes; one of the five is as we made it again
- POST   /{id}/restore    the last of these taken back
- POST   /{id}/again      one that was given up after it failed for two videos in a row is tried again
- PUT    /order           {ids}: the saved ones in this order
- POST   /model           {model}: videos are made with this video model from now on; the levels are then that model's own
All of them are about the video model in use (chosen_video_model), which `video_model` of the list names where it is not the usual one.
Every write answers with the list. It carries X-FreeVideo-Canvas: 1. An error is {error: {code}}.
"""
import copy
import hashlib
import json
import logging
import threading
import time
from collections import OrderedDict

from . import accel_sets, level_changes, level_choices
from .accel_again import ONCE
from .chosen_video_model import OWN, choose, current

BUILT_IN = ('fast', 'light', 'medium', 'high', 'max')
FIELDS = ('acceleration', 'first', 'second', 'size', 'cache')
SAMPLER, CACHE = 'sampler', 'step_cache'
PIECE = ('id', 'params', 'where', 'on')     # what is kept of a piece of a stack
USING = 'using'
KEPT_DAYS = 30          # a deleted one can be put back
GONE = 50
HEADER = 'X-FreeVideo-Canvas'
PREFIX = '/freevideo/levels'


def offered(data, family=OWN):
    """The levels that come with a model: the five of the usual one, and those of another that it has a row for in recommended.json.
    One more there is one more on every page."""
    if family == OWN:
        return BUILT_IN
    there = {row['when'].get('tier') for row in data['rows']}
    return tuple(name for name in BUILT_IN if name in there)


def level_of(data, family, identity):
    """`identity`, or where the model has none of that name of those that come with one, the next below it that it has, else its first.
    A person's own is given back as it is."""
    names = offered(data, family)
    if identity in names or identity not in BUILT_IN or not names:
        return identity
    return next((name for name in reversed(names) if BUILT_IN.index(name) < BUILT_IN.index(identity)), names[0])


class LevelError(Exception):
    def __init__(self, status, code):
        super().__init__(code)
        self.status, self.code = status, code


class Levels:
    """The levels of one installation as they are at this moment. `data`, `machine`, `rows`: the registered pieces, the computer and
    what can be chosen on it; `page`: whether the acceleration page is open to the person at all; `known`: whether the computer
    was looked at. Before that `machine` is any_machine, and nothing is said to be missing. `files(request)`: what is not on the disk."""

    def __init__(self, sets, data, machine, rows, page=True, known=True, files=None):
        from .accel_bench import Bench
        self.sets, self.data, self.machine, self.rows, self.page = sets, data, machine, rows, page
        self.bench, self.known, self.files = Bench(data, machine), known, files
        self.family = sets.family

    # ---- a stack and its five fields ---------------------------------------------------------------------------
    def _row(self, piece):
        return next((row for row in self.rows if any(first['piece'] == piece for first in row['first'])), None)

    def values(self, stack):
        """{piece, first, second, size, cache}: the fields of a stack, by what it runs as."""
        run = self.bench.resolved(stack)['sampler']
        two = bool(run.get('two_pass'))
        return dict(piece=next((entry['id'] for entry in stack if entry['slot'] == SAMPLER), None), first=run.get('steps'), second=run.get('refine_steps', 3) if two else 0,
                    size=run.get('upscale', 2) if two else None, cache=next((level_choices.cache_of(entry['id']) for entry in stack if entry['slot'] == CACHE), level_choices.NONE))

    def moved(self, have, changes):
        """The fields after `changes` ({field: value}), each other one going where it must (level_choices.move)."""
        if not isinstance(changes, dict) or not changes or not set(changes) <= set(FIELDS):
            raise LevelError(400, 'invalid_request')
        row = self._row(have['piece'])
        to = changes.get('acceleration', row and row['id'])
        if to is None or not any(one['id'] == to for one in self.rows):
            raise LevelError(409, 'not_here')
        if 'first' in changes and type(changes['first']) is not int:
            raise LevelError(400, 'invalid_request')
        if row is None or {'acceleration', 'first'} & set(changes):
            # Of a maker that is not here any more nothing is known but its counts: the chosen one starts from those.
            said = dict(id=row and row['id'], steps=have['first'], second=have['second'], scale=have['size'], cache=have['cache'], before=have.get('before'))
            after = level_choices.move(self.rows, said, to=to, steps=changes.get('first'))
        else:
            after = dict(id=to, steps=have['first'], second=have['second'], scale=have['size'], cache=have['cache'], before=have.get('before'))
        first = next(one for one in next(one for one in self.rows if one['id'] == to)['first'] if one['steps'] == after['steps'])
        if 'second' in changes:
            after['second'] = changes['second']
            left = {name: value for name, value in (after.get('before') or {}).items() if name == 'cache'}     # this one is the person's own
            if changes['second'] and after['cache'] != level_choices.NONE:
                left['cache'], after['cache'] = after['cache'], level_choices.NONE
            elif changes['second'] == 0 and after['cache'] == level_choices.NONE and left.get('cache') in first['caches']:
                after['cache'] = left.pop('cache')
            after['before'] = left
            if changes['second'] == 0:
                after['scale'] = None
            elif after['scale'] is None and first['scales']:
                after['scale'] = first['scales'][0]
        if 'size' in changes and changes['size'] is not None:
            after['scale'] = changes['size']
        if 'cache' in changes:
            after['cache'] = changes['cache']
        kept = after['cache'] == have['cache']          # one of another kind that was there already is no new choice
        if type(after['second']) is not int or after['second'] not in first['second'] or after['second'] and after['scale'] not in first['scales'] \
                or after['cache'] not in level_choices.caches(first, after['second']) and not kept:
            raise LevelError(409, 'not_together')
        return dict(piece=first['piece'], first=after['steps'], second=after['second'], size=after['scale'] if after['second'] else None, cache=after['cache'],
                    **(dict(before=after['before']) if after.get('before') else {}))

    def stack(self, base, values):
        """`base` with these fields and the rest of it as it was."""
        bench, values = self.bench, {field: values[field] for field in values if field != 'before'}
        bench.wear(base)
        if self.values(base) == values:
            return copy.deepcopy(base)
        for entry in [entry for entry in bench.stack if entry['slot'] == CACHE and entry['id'] != level_choices.piece_of(values['cache'])]:
            bench.take(CACHE, entry['id'])
        if not any(entry['id'] == values['piece'] for entry in bench.stack) and not bench.put(SAMPLER, values['piece']):
            raise LevelError(409, 'not_together')
        may = self.data['pieces'].get(values['piece'], {}).get('params', {})
        wanted = dict(steps=values['first'], two_pass=bool(values['second']), **(dict(refine_steps=values['second'], upscale=values['size']) if values['second'] else {}))
        wanted = {name: value for name, value in wanted.items() if may.get(name, {}).get('ready')}
        if wanted and not bench.adjust(SAMPLER, values['piece'], wanted):
            raise LevelError(409, 'not_together')
        if values['cache'] != level_choices.NONE and not any(entry['slot'] == CACHE for entry in bench.stack):
            chosen = level_choices.piece_of(values['cache'])
            if 'brought' in self.data['pieces'].get(chosen, {}) and bench.why_not(chosen):
                bench.wear([*bench.stack, dict(slot=CACHE, id=chosen, by='person')])      # its plugin is off or was removed: the level keeps it, and says so
            else:
                bench.put(CACHE, chosen)
        if self.values(bench.stack) != values:
            raise LevelError(409, 'not_together')
        return copy.deepcopy(bench.stack)

    def _others(self, stack):
        """{place: its pieces} of all a stack holds beside its way of sampling."""
        found = {}
        for entry in stack:
            if entry['slot'] != SAMPLER:
                found.setdefault(entry['slot'], []).append({name: copy.deepcopy(entry[name]) for name in PIECE if name in entry})
        return found

    def _rest(self, base, values, stack):
        """The places where `stack` holds something else than `base` with these fields."""
        ours, theirs = self._others(self.stack(base, values)), self._others(stack)
        return {slot: theirs.get(slot, []) for slot in dict.fromkeys([*ours, *theirs]) if theirs.get(slot, []) != ours.get(slot, [])}

    def dressed(self, base, values, rest):
        """`base` with these fields and what the person put in its other places. What cannot stand there now leaves the place to ours."""
        stack = self.stack(base, values)
        if not rest or not self.page:       # nothing of the page counts while it is closed
            return stack
        bench, fields = self.bench, self.values(stack)
        bench.wear(stack)
        for slot, pieces in rest.items():
            for piece in pieces:
                if 'brought' in self.data['pieces'].get(piece['id'], {}) and slot not in bench.slots_of(bench.stack):
                    continue
                if 'brought' in self.data['pieces'].get(piece['id'], {}) and bench.why_not(piece['id']):
                    bench.wear([*(entry for entry in bench.stack if entry['slot'] != slot), dict(piece, slot=slot, by='person')])      # as with the cache
            here = [entry['id'] for entry in bench.stack if entry['slot'] == slot]
            for done in [bench.take(slot, identity) for identity in here if not pieces] + [
                    not bench.why_not(piece['id']) and bench.put(slot, piece['id'], [slot], {name: piece[name] for name in PIECE[1:] if name in piece}) for piece in pieces]:
                if done and self.values(bench.stack) != fields:
                    bench.undo()
        return copy.deepcopy(bench.stack)

    # ---- the list ----------------------------------------------------------------------------------------------
    def built_in(self, kept, name):
        """(the stack one of the five is made with, its fields, those it has without a change, whether it is made without the
        person's changes because this computer cannot make them now); None: this computer has none of it."""
        base = self.bench.ready_made(name)
        if not base:
            return None
        changed = kept['levels'].get(name, {})
        usual, own, rest = self.values(base), _known(changed.get('values', {})), _places(changed)
        if not own and not rest:
            return base, usual, usual, False
        values = said = dict(usual, **own, **taken_away(changed))
        try:
            # Ours may have moved on since: what does not go together any more ends at the nearest that does.
            row = self._row(values['piece'])
            if row is None:
                raise LevelError(409, 'not_here')
            first = next((one for one in row['first'] if one['steps'] == values['first']), None)
            if first is None or values['second'] not in first['second'] or values['second'] and values['size'] not in first['scales']:
                values = self.moved(dict(values, first=values['first']), dict(first=values['first']))
            return self.dressed(base, values, rest), values, usual, False
        except LevelError:
            pass
        except Exception as error:      # noqa: BLE001 - whatever stands there, the five are there as we made them
            logging.warning('[FreeVideo] A changed quality level could not be read (%s).', type(error).__name__)
        return base, dict(said, size=said['size'] if said['second'] else None), usual, True

    def _view(self, identity, name, stack, values, usual=None, lost=False):
        from .accel_known import for_references
        from .accel_page import as_request
        request = as_request(self.data, stack, self.machine)
        if request and not self.page:
            # Nothing of the page counts while it is closed: the steps do, another model does not.
            request = None if request.get('model') else dict(request, attention='')
        row = self._row(values['piece'])
        light = {entry['slot']: entry['id'] for entry in self.bench.ready_made('light')}
        more = [self.data['pieces'].get(entry['id'], {}).get('show', {}).get('name') or '' for entry in stack
                if entry['slot'] not in (SAMPLER, CACHE, 'model') and light.get(entry['slot']) != entry['id']]
        rest = list(self._rest(self.bench.ready_made(identity), values, stack)) if usual is not None and self.page and not lost else []

        def shown(said):
            piece = said['piece']
            return dict({field: said[field] for field in FIELDS[1:]}, acceleration=(self._row(piece) or {}).get('id') or piece)
        at = named(identity, stack)
        _remember(at, request)
        can, why, missing = bool(request) and row is not None and not lost, None, []
        if not can:
            why, missing = self._lacks(stack, values['piece'])
        elif usual is None or shown(values) != shown(usual) or rest:
            missing = self._missing(request)
        return dict(id=identity, own=usual is None, name=name, values=shown(values), default=shown(usual) if usual else None, before=values.get('before'),
                    changed=[field for field in FIELDS if usual and shown(values)[field] != shown(usual)[field]] + rest, usable=can,
                    why=why, missing=missing, request=request, more=list(dict.fromkeys(filter(None, more))) if self.page else [],
                    # There only where a piece is not made for requests with references: such a request is made at the level all the same.
                    at=at, **({} if all(for_references(self.data['pieces'].get(entry['id'], {})) for entry in stack) else dict(references=False)))

    def _lacks(self, stack, piece):
        """(why a level cannot be used here, [what it is, as accel_again names what is missing]). 'removed': something the person
        had added, and took away since; 'this_computer': this graphics card or this installation cannot run it; 'not_here': neither
        can be said, or it is not offered any more."""
        from .schemes import resolve
        found = []
        for identity in dict.fromkeys([piece, *(entry['id'] for entry in stack)]):
            reason = identity and resolve.usable(self.data, identity, self.machine)
            if reason:
                known = self.data['pieces'].get(identity, {})
                kind = (known.get('slots') or [identity.split('/')[0]])[0]
                found.append((reason, dict(kind=SAMPLER if kind == 'user' else kind, id=identity, name=known.get('show', {}).get('name') or '', bytes=0, can=False, state='absent')))
        # Another attention or step cache is taken by itself where one cannot be used: only alone it is what a level lacks.
        found = [one for one in found if one[1]['kind'] in (SAMPLER, 'model')] or found
        reasons = {'removed' if row['id'].startswith('user/') else 'not_here' if reason in ('planned', 'unknown') else 'this_computer' for reason, row in found}
        return next((why for why in ('removed', 'this_computer') if why in reasons), 'not_here'), [row for _, row in found]

    def name(self, acceleration):
        """What the acceleration of a level (`values`) is called; '' for one that is not known here any more."""
        row = next((row for row in self.rows if row['id'] == acceleration), None)
        piece = row['first'][0]['piece'] if row else acceleration
        return str(self.data['pieces'].get(piece, {}).get('show', {}).get('name') or '')

    def _missing(self, request):
        """What of its files is not on this computer, as accel_again names it; the level can be chosen all the same."""
        try:
            return self.files(request) if self.files and self.known else []
        except Exception as error:      # noqa: BLE001 - it is said when a video is asked for
            logging.warning('[FreeVideo] The files of a quality level could not be looked for (%s).', type(error).__name__)
            return []

    def listing(self, kept=None):
        kept = _read(self.sets) if kept is None else kept
        rows, stopped = [], kept.get('given_up') if isinstance(kept.get('given_up'), list) else []
        for name in BUILT_IN:
            found = self.built_in(kept, name)
            if found:
                row = self._view(name, None, *found)
                if not row['usable'] and not found[3]:      # the choices are known, and yet no video can be made with them here
                    row = self._view(name, None, self.bench.ready_made(name), found[1], found[2], True)
                rows.append(row)
        names = []
        for row in kept['sets']:
            # A name from before the five were asked for is shown apart from theirs, and stays in the file as it was written.
            names.append(accel_sets.named(row['name'], [*accel_sets.level_names(), *names]))
            try:
                rows.append(self._view(row['uid'], names[-1], row['stack'], self.values(row['stack'])))
            except Exception as error:  # noqa: BLE001 - one that cannot be read hides no other, and stays in the file
                logging.warning('[FreeVideo] A saved quality level could not be read (%s).', type(error).__name__)
        for row in rows:
            row['stopped'] = row['at'] in stopped
        using = kept['using']
        unsaved = bool(self.page and using) and not any(self.bench.alike(row['stack'], using['stack']) for row in kept['sets']) \
            and not any(self.bench.alike(self.bench.ready_made(name), using['stack']) for name in BUILT_IN if self.bench.ready_made(name))
        # What can be used here changes without the file, once the computer is known or a part was installed: another list has another rev.
        # A download that goes on is no other list.
        seen = hashlib.sha256(json.dumps([{name: row[name] for name in row if name != 'missing'} for row in rows], sort_keys=True, default=str).encode()).hexdigest()[:12]
        return dict(rev='%x-%x-%s' % (*(self.sets.stamp() or (0, 0)), seen), levels=rows, unsaved=unsaved, **({} if self.known else dict(unknown=True)),
                    **({} if self.family == OWN else dict(video_model=self.family)),
                    moved={at: one for at, one in kept['moved'].items() if any(row['id'] == one for row in rows)} if isinstance(kept.get('moved'), dict) else {})

    # ---- what a person does ------------------------------------------------------------------------------------
    def _set(self, kept, identity):
        row = next((row for row in kept['sets'] if row['uid'] == identity), None)
        if row is None:
            raise LevelError(410 if any(one['row']['uid'] == identity for one in kept['removed_sets']) else 404,
                             'deleted' if any(one['row']['uid'] == identity for one in kept['removed_sets']) else 'absent')
        return row

    def _five(self, kept, name, values, usual, rest):
        """Writes what of `values` and `rest` is not as we made it."""
        old, before = kept['levels'].pop(name, {}), taken_away(values)
        values = {field: values[field] for field in values if field != 'before'}
        own = {field: values[field] for field in values if values[field] != usual[field]}
        if own or rest:
            # What a newer version wrote beside them stays.
            kept['levels'][name] = dict({key: old[key] for key in old if key not in ('before', 'rest')}, **before, **(dict(rest=rest) if rest else {}),
                                        values=dict({field: said for field, said in old.get('values', {}).items() if field not in values}, **own))
        kept['levels_before'].pop(name, None)       # a reset is taken back only until the next change

    def _fields(self, listing, identity):
        return next((row['values'] for row in listing['levels'] if row['id'] == identity), None)

    @staticmethod
    def _also(before, after, changes):
        """{also_changed} of an answer: the fields a change took with it that it did not name; nothing where there are none."""
        also = {field: {'from': before[field], 'to': after[field]} for field in FIELDS
                 if field not in changes and field in before and field in after and before[field] != after[field]} if before and after else {}
        return dict(also_changed=also) if also else {}

    def change(self, identity, changes):
        before = self._fields(self.listing(), identity)

        def work(kept):
            kept['waiting'].pop(identity, None)
            if identity in BUILT_IN:
                found = self.built_in(kept, identity)
                if found is None:
                    raise LevelError(409, 'not_here')
                values = self.moved(found[1], changes)
                ours, now = self._row(found[2]['piece']), self._row(found[1]['piece'])
                if set(changes) == {'acceleration'} and ours is not None and ours is not now and changes['acceleration'] == ours['id']:
                    values = dict(found[2])         # back to the one it is made with: all as we made it
                self.stack(self.bench.ready_made(identity), values)      # what cannot be put together is not kept
                # What is not used now, as with another acceleration or while its file is gone, is not forgotten for that.
                self._five(kept, identity, values, found[2], _places(kept['levels'].get(identity)))
            else:
                row = self._set(kept, identity)
                values = self.moved(dict(self.values(row['stack']), **taken_away(row)), changes)
                row['stack'] = self.stack(row['stack'], values)
                row.pop('before', None)
                row.update(taken_away(values))
        result = self._write(work)
        return dict(result, **self._also(before, self._fields(result, identity), changes))

    def wear(self, identity, stack, before=None):
        """A level as the acceleration page has put it together. `before`: what a count of steps took away (level_choices.move),
        where the fields are others now. Nothing it waited for is waited for any more."""
        return self._write(lambda kept: self._wear(kept, identity, stack, before))

    def give(self, stacks):
        """Several levels at once, {level: (stack, before)}: all of them or none."""
        def work(kept):
            for identity, (stack, before) in stacks.items():
                self._wear(kept, identity, stack, before)
        return self._write(work)

    def written(self, kept, identity):
        """What the file says of a level, for put_back: of one of the five its changes (None: as we made it), of a saved one its row."""
        return copy.deepcopy(kept['levels'].get(identity) if identity in BUILT_IN else next((row for row in kept['sets'] if row['uid'] == identity), None))

    def put_back(self, were):
        """{level: written()} as it was, all at once. A saved one that was deleted since stays so, and keeps a new name."""
        def work(kept):
            for identity, was in were.items():
                kept['waiting'].pop(identity, None)
                if identity in BUILT_IN:
                    kept['levels'].pop(identity, None)
                    if was:
                        kept['levels'][identity] = copy.deepcopy(was)
                else:
                    kept['sets'][:] = [dict(was, name=row['name']) if was and row['uid'] == identity else row for row in kept['sets']]
        return self._write(work)

    def arrived(self, identity, waited):
        """What a level waited for is here: it has it from now on, unless something else was chosen since."""
        def work(kept):
            if kept['waiting'].get(identity) != waited:
                return
            try:
                self._wear(kept, identity, waited['stack'], taken_away(waited).get('before'))
            except LevelError as error:     # the level is gone, or what was chosen goes together no more
                logging.warning('[FreeVideo] What a quality level waited for could not be put on (%s).', error.code)
                del kept['waiting'][identity]
        return self._write(work)

    def _wear(self, kept, identity, stack, before=None):
        values, before = self.values(stack), dict(before=before) if before else {}
        if identity not in BUILT_IN:
            row = self._set(kept, identity)
            if values != self.values(row['stack']):
                row.pop('before', None)
                row.update(before)
            row['stack'] = copy.deepcopy(stack)
            kept['waiting'].pop(identity, None)
            return
        found, ours = self.built_in(kept, identity), self.bench.ready_made(identity)
        if found is None:
            raise LevelError(409, 'not_here')
        seen, given = self._others(found[0]), self._others(stack)
        rest = dict(self._rest(ours, values, stack), **{slot: pieces for slot, pieces in _places(kept['levels'].get(identity)).items() if seen.get(slot) == given.get(slot)})
        if not self.bench.alike(self.dressed(ours, values, rest), stack):
            raise LevelError(409, 'not_together')
        now = {field: found[1][field] for field in values}
        self._five(kept, identity, dict(values, **(taken_away(found[1]) if now == values else before)), found[2], rest)
        kept['waiting'].pop(identity, None)

    def create(self, name, source='light', changes=None):
        before = self._fields(self.listing(), source) if changes and isinstance(source, str) else None

        def work(kept):
            if source == USING:
                if not kept['using']:
                    raise LevelError(404, 'absent')
                stack = kept['using']['stack']
            elif source in BUILT_IN:
                found = self.built_in(kept, source)
                if found is None:
                    raise LevelError(409, 'not_here')
                # Of one that is made as ours, what is seen is not what its stack makes: it is put together, or refused.
                stack = self.stack(found[0], self.moved(found[1], changes or dict(first=found[1]['first']))) if found[3] else found[0]
            else:
                stack = self._set(kept, source)['stack']
            if changes and not (source in BUILT_IN and found[3]):
                stack = self.stack(stack, self.moved(self.values(stack), changes))
            if not isinstance(name, str) or not accel_sets.named(name):
                raise LevelError(400, 'bad_name')
            row = accel_sets.new_set(kept, name, stack)
            kept['sets'].append(row)
            self.made = row['uid']
        result = self._write(work)
        return dict(result, made=self.made, **self._also(before, self._fields(result, self.made), changes or {}))

    def rename(self, identity, name):
        def work(kept):
            row = self._set(kept, identity)
            row['name'] = accel_sets.free_name(kept, name, row) if isinstance(name, str) and accel_sets.named(name) else row['name']
        return self._write(work)

    def remove(self, identity, now=None):
        now = now or time.time()

        def work(kept):
            kept['waiting'].pop(identity, None)
            if identity in BUILT_IN:
                old = kept['levels'].pop(identity, None)
                if old:
                    kept['levels_before'][identity] = old
                return                      # pressed twice, the first one can still be taken back
            if any(one['row']['uid'] == identity for one in kept['removed_sets']):
                return                      # by another page a moment ago
            row = self._set(kept, identity)
            kept['removed_sets'].append(dict(row=row, at=kept['sets'].index(row), deleted_at=now))
            kept['sets'].remove(row)
        return self._write(work, now)

    def restore_five(self):
        """All of the five as we made them; returns those that had a change, for restore() to bring back. A person's own
        levels are not touched."""
        changed = []

        def work(kept):
            changed.clear()
            for identity in BUILT_IN:
                kept['waiting'].pop(identity, None)
                old = kept['levels'].pop(identity, None)
                if old:
                    kept['levels_before'][identity] = old
                    changed.append(identity)
        self._write(work)
        return changed

    def restore(self, identity):
        def work(kept):
            if identity in BUILT_IN:
                old = kept['levels_before'].pop(identity, None)
                if old and identity not in kept['levels']:       # changed again since: that stays
                    kept['levels'][identity] = old
                return
            gone = next((one for one in kept['removed_sets'] if one['row']['uid'] == identity), None)
            if gone is None:
                self._set(kept, identity)
                return
            kept['removed_sets'].remove(gone)
            kept['sets'].insert(gone['at'], dict(gone['row'], name=accel_sets.free_name(kept, gone['row']['name']) or identity))
        return self._write(work)

    def again(self, identity):
        """One that was turned off, as its videos failed twice in a row, is tried again."""
        at = next((row['at'] for row in self.listing()['levels'] if row['id'] == identity), None)

        def work(kept):
            if at is None:
                self._set(kept, identity)
            if isinstance(kept.get('given_up'), list):
                kept['given_up'][:] = [one for one in kept['given_up'] if one != at]
        return self._write(work)

    def order(self, ids):
        def work(kept):
            if not isinstance(ids, list) or not all(isinstance(one, str) for one in ids):
                raise LevelError(400, 'invalid_request')
            at = {identity: number for number, identity in enumerate(ids)}
            kept['sets'].sort(key=lambda row: at.get(row['uid'], len(at)))      # one saved meanwhile stays behind them
        return self._write(work)

    def _write(self, work, now=None):
        def change(value):
            kept = whole(value)
            # What this version cannot read is another version's, and stays.
            strange = {name: {key: row for key, row in value[name].items() if key not in kept[name]} if isinstance(value.get(name), dict) else {}
                       for name in ('levels', 'levels_before')}
            work(kept)
            limit = (now or time.time()) - KEPT_DAYS * 86400
            value.update(sets=kept['sets'], levels=dict(strange['levels'], **kept['levels']), levels_before=dict(strange['levels_before'], **kept['levels_before']),
                         removed_sets=[one for one in kept['removed_sets'] if one['deleted_at'] > limit][-GONE:], waiting=kept['waiting'])
            for name in ('levels', 'levels_before', 'removed_sets', 'waiting'):
                if not value[name]:
                    del value[name]
        self.sets.change(change)
        return self.listing()


def named(identity, stack):
    """A level with what it has now: another stack is another name (`at`), also for being turned off after failures."""
    return hashlib.sha256(json.dumps([identity, stack], sort_keys=True).encode()).hexdigest()[:8]


def taken_away(said):
    """{before} of a level: what a count of steps took away from it (level_choices.move); nothing where none can be read."""
    said = said.get('before') if isinstance(said, dict) else None
    kinds = dict(second=int, scale=(int, float, type(None)), cache=str)
    said = {name: said[name] for name, kind in kinds.items() if isinstance(said.get(name), kind) and name in said and type(said[name]) is not bool} if isinstance(said, dict) else {}
    return dict(before=said) if said else {}


def _places(said):
    """{place: [pieces]} a person put on one of the five beside its fields, as far as they can be read."""
    said = said.get('rest') if isinstance(said, dict) else None
    return {slot: [dict(piece) for piece in pieces] for slot, pieces in said.items() if isinstance(pieces, list) and all(
        isinstance(piece, dict) and isinstance(piece.get('id'), str) and isinstance(piece.get('params', {}), dict) for piece in pieces)} if isinstance(said, dict) else {}


def _known(values):
    """The fields of a level that can be read, whatever else stands there."""
    kinds = dict(piece=str, first=int, second=int, size=(int, float), cache=str)
    return {field: values[field] for field, kind in kinds.items()
            if field in values and (isinstance(values[field], kind) and type(values[field]) is not bool or field == 'size' and values[field] is None)}


def whole(value):
    """The kept file with what this module keeps in it, each thing that cannot be read left out."""
    def fields(name):
        rows = value.get(name) if isinstance(value.get(name), dict) else {}
        return {key: dict(row, values=dict(row['values'])) for key, row in rows.items() if isinstance(row, dict) and isinstance(row.get('values'), dict)}
    gone = [one for one in value.get('removed_sets') if isinstance(one, dict) and isinstance(one.get('row'), dict) and isinstance(one['row'].get('uid'), str)
            and isinstance(one['row'].get('name'), str) and isinstance(one['row'].get('stack'), list) and type(one.get('at')) is int
            and type(one.get('deleted_at')) in (int, float)] if isinstance(value.get('removed_sets'), list) else []
    return dict(value, levels=fields('levels'), levels_before=fields('levels_before'), removed_sets=gone, sets=list(value['sets']), waiting=dict(value.get('waiting') or {}))


def _read(sets):
    return whole(sets.read())


class _Held(accel_sets.Sets):
    """The file while it cannot be read: as if there were none."""
    def read(self):
        return dict(schema=accel_sets.SCHEMA, using=None, sets=[], ask=None)

    def stamp(self):
        return None


def here(root, held=False, family=OWN):
    """The levels of an installation, on the computer it is on; `held`: the five as we made them, without the file. `family`: of
    which video model. The usual one's are what is asked for wherever nothing else is said, also while another one is in use."""
    from . import accel_use
    from .accel_page import any_machine
    from .schemes import resolve
    sets, page = (_Held if held else accel_sets.Sets)(root, family), accel_use.shown()
    data = accel_use._data(sets.read(), family)
    if not page:
        from .schemes.read import eight_first
        data = eight_first(data)
    machine, known = any_machine(data), True
    if page:
        try:
            machine = accel_use.machine(root)
        except accel_use.NotKnown:
            known = False           # looked at a moment later; until then nothing is called useless
    # Asked once: what can be chosen and what can be used come from the same answer.
    rows = level_choices.choices(data, usable=(lambda identity: resolve.usable(data, identity, machine)) if page else lambda identity: None, accelerations=page)
    levels = Levels(sets, data, machine, rows, page, known, _files(root, data) if page else None)
    for identity, waited in (_read(sets)['waiting'] if page else {}).items():       # the launcher looks as well, while its page is open
        if accel_use._here(root, waited):
            try:
                levels.arrived(identity, waited)
            except OSError as error:    # it cannot be written now: asked again the next time
                logging.warning('[FreeVideo] What a quality level waited for could not be written (%s).', type(error).__name__)
    return levels


def _files(root, data):
    """files(request) for the levels of one answer: the download queue is read once for all of them, and only when one asks."""
    from types import SimpleNamespace

    from . import accel_again
    read = []

    def table():
        if not read:
            read.append(accel_again._queue(root)[0].table())
        return read[0]
    return lambda request: accel_again._missing(root, data, request, (), SimpleNamespace(table=table))


_seen, _seen_lock = OrderedDict(), threading.Lock()     # at -> request: what the pages were shown and jobs were made with


def _remember(at, request):
    if request:
        with _seen_lock:
            _seen[at] = request
            _seen.move_to_end(at)
            while len(_seen) > 500:
                _seen.popitem(last=False)


def _folder(root):
    return root() if callable(root) else root


def numbers(root, identity, family=None):
    """What a request says for a level: {id, at, request} with everything written out (accel_page.as_request), so that a later change
    of the level changes nothing that waits. None: one of the five as we made it, or one that cannot be had here, which is made so.
    LevelError: there is no such level, or a saved one cannot be made on this computer. `family`: a level of that video model, not of the
    one in use."""
    folder = _folder(root)
    family = family or current(folder, installed=True)
    kept = _read(accel_sets.Sets(folder, family))
    if family == OWN and identity in BUILT_IN and identity not in kept['levels'] and identity not in kept['waiting']:
        return None                     # nearly always: nothing else is read
    if identity.startswith(ONCE):       # as an earlier video was made, of no level (accel_again)
        with _seen_lock:
            said = _seen.get(identity)
        if said is None:
            raise LevelError(404, 'absent')
        return dict(id=identity, at=identity, request=said)
    known = here(folder, family=family)
    return _asked(known.listing()['levels'], level_of(known.bench.data, family, identity), family)


def _asked(rows, identity, family=OWN):
    row = next((row for row in rows if row['id'] == identity), None)
    if row is None and identity not in BUILT_IN:
        raise LevelError(404, 'absent')
    # What a level of another model than the usual one is made with is always written out: nothing else says it.
    if row is not None and row['usable'] and (row['own'] or row['changed'] or family != OWN):
        return dict(id=identity, at=row['at'], request=row['request'])
    if row is not None and row['own']:
        raise LevelError(409, 'not_here')
    return None


NOT_USED = ('files', 'deleted', 'this_computer', 'this_video', 'asked')       # why a video was not made with what was chosen


def _why_not(row, why=None):
    """A row of the list as `not_used` says it."""
    said = {'removed': 'deleted'}.get(row['why'], 'this_computer') if not row['usable'] else why or ('files' if row['missing'] else 'asked')
    lacks = [one['name'] for one in row['missing'] if one.get('name')]
    return dict(name=(row.get('piece_name') or (lacks[0] if lacks else ''))[:200], why=said)


def video_model(root):
    """The video model the levels are of now (chosen_video_model.current), also while its files are still to come."""
    return current(_folder(root))


def video_steps(root, identity, family, steps=None):
    """(steps, options) of a level of this video model, for a request that names the model and not its steps; None: it has no such
    level, or it cannot be read now. A saved level is that model's own only; for one of the five that the model has not, it is made at
    the next below (level_of). `steps`: a number of the request's own, made the way of the first of the five that has as many or more, so
    that few steps are never made the way that needs many. Steps and way go together: where this computer's levels do not say them, they
    are those of the level as it comes with the model, and never the steps alone."""
    def read():
        known = here(_folder(root), family=family)
        return level_of(known.bench.data, family, identity), {row['id']: row['request'] for row in known.listing()['levels']}

    for levels_of in (read, lambda: _shipped(identity, family)):
        try:
            name, found = levels_of()
        except Exception as error:          # noqa: BLE001 - as the model came, or with the steps it is usually made with
            logging.warning('[FreeVideo] The steps of a quality level could not be read (%s).', type(error).__name__)
            continue
        said = found.get(name)
        if steps is not None and (said is None or said['base_steps'] != steps):
            five = sorted((found[one] for one in BUILT_IN if found.get(one)), key=lambda one: one['base_steps'])
            near = next((one for one in five if one['base_steps'] >= steps), five[-1] if five else None)
            said = near and dict(near, base_steps=steps)
        if said and said.get('video_model', OWN) == family:
            return said['base_steps'], dict(said.get('video_options') or {})
    return None


def _shipped(identity, family):
    """(the level, {level: request}) of this video model as it came, without anything of this computer or of what a person changed."""
    from .accel_bench import Bench
    from .accel_page import any_machine, as_request
    from .chosen_video_model import data_of
    data = data_of(family)
    if not offered(data, family):
        return identity, {}         # one that a plugin brought has the steps it says itself
    machine = any_machine(data)
    bench = Bench(data, machine)
    return level_of(data, family, identity), {name: as_request(data, bench.ready_made(name), machine) for name in offered(data, family)}


def video_levels(root, family):
    """[{id, steps}] of the levels this video model has now, in the order they are shown."""
    return [dict(id=row['id'], steps=(row['request'] or {}).get('base_steps')) for row in here(_folder(root), family=family).listing()['levels']]


def not_used(root, identity, why=None, parts=False):
    """{name, why} of the acceleration a person put on this level, for a video that is made without it; None: the level is as we made
    it. `why` (NOT_USED) is worked out here: with files gone, or on a computer that cannot use it, that is the reason whatever was
    asked; else it is `why`, or 'asked': the person chose the recommended one for this video.
    `parts`: it is made in parts, goes on from a video, redraws an area or is on a sound used as it is, which the Fast way never does,
    so nobody was asked. `name` is '' where nobody knows it any more."""
    try:
        if identity == USING:
            from . import accel_use
            said = accel_use.lost(_folder(root))
            return said and dict(name=said['name'], why=said['why'])
        if identity.startswith(ONCE):   # as an earlier video was made: no level has its name
            return dict(name='', why=why or 'asked')
        levels = here(_folder(root), family=current(_folder(root)))
        row = next((row for row in levels.listing()['levels'] if row['id'] == identity), None)
        if row is None:
            return None if identity in BUILT_IN else dict(name='', why='deleted')
        if not (row['own'] or row['changed']):
            return None
        said = _why_not(dict(row, piece_name=levels.name(row['values']['acceleration'])), why)
        fast = (row['request'] or {}).get('fast_mode') not in (None, 'none')
        return dict(said, why='this_video') if parts and fast and said['why'] == 'asked' else said
    except Exception as error:          # noqa: BLE001 - the video is made all the same, and its record says nothing of it
        logging.warning('[FreeVideo] What a video is made without could not be noted (%s).', type(error).__name__)
        return None


def gone_at(root, at):
    """{name, why} for a video whose level (`at`) or set in use had its files here when it was asked for, and not when its turn came."""
    name = ''
    try:
        levels = here(_folder(root))
        row = next((row for row in levels.listing()['levels'] if at and row['at'] == at), None)
        using = _read(levels.sets)['using']
        if row:
            name = levels.name(row['values']['acceleration'])
        elif using and using.get('at') == at:
            name = lost(root, using['stack'])['name']
    except Exception as error:          # noqa: BLE001 - it is said without the name
        logging.warning('[FreeVideo] What a video is made without could not be named (%s).', type(error).__name__)
    return dict(name=name[:200], why='files')


def lost(root, stack):
    """{name, why, missing} of a set in use that no video can be made with now, as a row of the list says it (accel_use.told)."""
    from .accel_page import as_request
    levels = here(_folder(root))
    values = levels.values(stack)
    row = levels._view(USING, None, stack, values)
    # This computer can run it: then its files are what is not here.
    row['usable'] = row['usable'] or as_request(levels.data, stack, levels.machine) is not None
    said = _why_not(dict(row, piece_name=levels.name(row['values']['acceleration'])), 'files')
    return dict(said, missing=row['missing'])


def kept(root, at):
    """{at, request} of the level that a request was made with (numbers), as a waiting job keeps it (accel_use.kept), also when it was
    changed since the page showed it; None: that was before this service was started, and it is another now, or no level at all."""
    with _seen_lock:
        said = _seen.get(at)
    if said:
        return dict(at=at, request=said)
    folder = _folder(root)
    for family in dict.fromkeys((OWN, current(folder))) if at else ():
        said = _read(accel_sets.Sets(folder, family))
        if family == OWN and not said['levels'] and not said['sets']:
            continue
        found = next((dict(at=at, request=row['request']) for row in here(folder, family=family).listing()['levels'] if row['at'] == at and row['request']), None)
        if found:
            return found
    return None


def not_used_at(root, at, why):
    """not_used() of the level a request names by its `at`; None also where no level of now has it."""
    try:
        identity = next((row['id'] for row in here(_folder(root)).listing()['levels'] if row['at'] == at), None)
    except Exception as error:          # noqa: BLE001 - as not_used
        logging.warning('[FreeVideo] What a video is made without could not be noted (%s).', type(error).__name__)
        return None
    return identity and not_used(root, identity, why)


def changed(root, family=None):
    """Which of the five are not as we made them for the usual model: all of them while another one is in use. None where that
    cannot be read. `family`: of that video model, whichever is in use."""
    try:
        if (family or current(_folder(root), installed=True)) != OWN:
            return set(BUILT_IN)
        return set(_read(accel_sets.Sets(_folder(root)))['levels']) & set(BUILT_IN)
    except (OSError, ValueError):
        return set()


def ready(root, asked=False):
    """Wait until it is known what computer this is, where a level needs that (`asked`: a saved one is named). With no lock held."""
    from . import accel_use
    try:
        folder = _folder(root)
        family = current(folder)
        kept = _read(accel_sets.Sets(folder, family))
        if accel_use.shown() and (asked or family != OWN or kept['levels'] or kept['waiting']):
            accel_use.machine(folder, accel_use.ANSWER)
    except Exception as error:          # noqa: BLE001 - it is made all the same, as what is known then says
        logging.warning('[FreeVideo] A video is made before the computer was looked at (%s).', type(error).__name__)


_lock = threading.Lock()


def admit(request, write):
    """Who may call, here and on the acceleration page's routes: this computer's page and the devices the user let in, and a
    write carries X-FreeVideo-Canvas: 1. LevelError or agent.jobs.JobError."""
    from .agent import access
    from .user_store import writes_allowed
    access.check(request, local=True, lan=True)
    if write and (request.headers.get(HEADER) != '1' or not writes_allowed(request)):
        raise LevelError(403, 'forbidden')


def register_routes(server, web, root):
    import asyncio

    async def answered(request, work, write=True):
        from .agent.jobs import JobError
        from .user_store import StoreError, _read_json

        def reply(value, status=200):
            return web.json_response(value, status=status, headers={'Cache-Control': 'no-store'})
        try:
            admit(request, write)
            body = await _read_json(request, 64 * 1024) if write and request.can_read_body else {}
            values = request.query
            wanted = None if write else values.get('video_model')

            def asked_of():
                """The model whose levels are read where the page names one: a canvas has cards of several."""
                if not wanted or wanted == OWN:
                    return wanted
                from . import video_models
                if video_models.find(wanted) is None:
                    raise LevelError(404, 'absent')
                return wanted

            def run():
                try:
                    family = asked_of() or current(root())
                    levels = here(root(), family=family)       # it may wait until the computer was looked at: with no lock held
                except OSError:
                    if write:
                        raise
                    return dict(here(root(), held=True, family=family).listing(), unread=True)
                if not write:
                    return work(levels, body)
                with _lock:
                    return work(levels, body)
            return reply(await asyncio.to_thread(run))
        except JobError:
            return reply(dict(error=dict(code='forbidden')), 403)
        except (LevelError, StoreError) as error:
            return reply(dict(error=dict(code=error.code)), error.status)
        except OSError as error:
            logging.warning('[FreeVideo] The quality levels could not be read or written (%s).', type(error).__name__)
            return reply(dict(error=dict(code='unavailable')), 503)

    def altered(levels, identity, body):
        if set(body) == {'name'}:
            return levels.rename(identity, body['name'])
        if set(body) != {'changes'}:
            raise LevelError(400, 'invalid_request')
        return levels.change(identity, body['changes'])

    def made(levels, body):
        if 'name' not in body or not set(body) <= {'name', 'from', 'changes'}:
            raise LevelError(400, 'invalid_request')
        return levels.create(body['name'], body.get('from', 'light'), body.get('changes'))

    @server.routes.get(PREFIX)
    async def level_list(request):
        # As it is once what was just chosen is written: whoever reads this may be about to ask for a video (level_changes).
        settled = await level_changes.settled(root)
        return await answered(request, lambda levels, _: dict(levels.listing(), **({} if settled else dict(unsettled=True))), write=False)

    @server.routes.post(PREFIX)
    async def level_create(request):
        return await answered(request, made)

    @server.routes.put(PREFIX + '/order')
    async def level_order(request):
        return await answered(request, lambda levels, body: levels.order(body.get('ids')))

    @server.routes.post(PREFIX + '/model')
    async def level_model(request):
        def work(_levels, body):
            if set(body) != {'model'} or not isinstance(body['model'], str):
                raise LevelError(400, 'invalid_request')
            try:
                family = choose(root(), body['model'])
            except ValueError:
                raise LevelError(404, 'absent') from None
            return here(root(), family=family).listing()
        return await answered(request, work)

    @server.routes.patch(PREFIX + '/{id}')
    async def level_change(request):
        return await answered(request, lambda levels, body: altered(levels, request.match_info['id'], body))

    @server.routes.delete(PREFIX + '/{id}')
    async def level_delete(request):
        return await answered(request, lambda levels, _: levels.remove(request.match_info['id']))

    @server.routes.post(PREFIX + '/{id}/again')
    async def level_again(request):
        return await answered(request, lambda levels, _: levels.again(request.match_info['id']))

    @server.routes.post(PREFIX + '/{id}/restore')
    async def level_restore(request):
        return await answered(request, lambda levels, _: levels.restore(request.match_info['id']))
