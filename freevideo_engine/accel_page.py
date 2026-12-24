"""The acceleration page's one worker: joins the stack being put together (accel_bench) with what the installation has
(accel_facts), the estimate, the downloads and what is kept (accel_sets). No window here; launcher_accel.py hands it to QML.

Every method is called from one thread and may take a moment; `view()` is what the page draws.
"""
import json
import logging
import time

from . import accel_code, accel_link, accel_sets
from .accel_bench import SETS, Bench
from .schemes import read, resolve

LONG = 15           # seconds: from here on a length that does not fit at once is planned in parts


class Seconds:
    """capabilities.request_seconds for the length and size asked for; a longer video is the sum of its parts."""

    def __init__(self, machine, records, version=None):
        self.machine, self.records, self.version, self._known = machine, records, version, {}

    def __call__(self, plan, ask):
        key = json.dumps([plan, ask], sort_keys=True)
        if key not in self._known:
            if len(self._known) > 5000:
                self._known.clear()
            self._known[key] = self._work_out(plan, ask)
        return self._known[key]

    def _one(self, plan, size, frames):
        key = json.dumps([plan, size, frames], sort_keys=True)
        if key not in self._known:
            self._known[key] = self._request(plan, size, frames)
        return self._known[key]

    def _request(self, plan, size, frames):
        from .capabilities import request_seconds
        sampler = plan['sampler']
        try:
            return request_seconds(
                self.machine, self.records, width=size['width'], height=size['height'], frames=frames, steps=sampler['steps'],
                two_pass=bool(sampler.get('two_pass')), adapters=False, step_cache=plan['step_cache'],
                upscale=sampler.get('upscale', 2), version=self.version, **(dict(fast_mode='fast2') if plan['fast'] else {}))
        except (ValueError, KeyError, TypeError):
            return None         # a count of steps the estimate has no table for

    def _work_out(self, plan, ask):
        from .capabilities import sizes_for
        from .chain_plan import PlanError, plan as parts
        from .geometry import geometry
        size = min(sizes_for(ask['ratio']), key=lambda row: abs(row['pixels'] - ask['pixels']))
        if ask['seconds'] < 2 * LONG:
            whole = self._one(plan, size, geometry(seconds=ask['seconds'])['frames'])
            if whole is not None:
                return whole
        for longest in range(LONG, 2, -1):
            frames = geometry(seconds=longest)['frames']
            if self._one(plan, size, frames) is None:
                continue
            try:
                blocks = parts(ask['seconds'], max_frames=frames, block_seconds=longest if longest < LONG else None)['blocks']
            except PlanError:
                return None
            each = [self._one(plan, size, block['frames']) for block in blocks]
            return None if None in each else sum(each)
        return None


def as_request(data, stack, machine):
    """What a video's request says for a stack (generation.FIELDS): what the engine works out from it on this computer, so that a
    piece it cannot use is not asked for. The weights are the installation's."""
    got = resolve.resolve(data, stack, machine)
    if got['state'] == 'cannot_run':
        return None
    used, sampler = got['used'], got['sampler']
    def name(slot):
        return used[slot + '/1']['id'].split('/')[-1] if slot + '/1' in used else None
    places = ('attention_global', 'attention_window')
    both = [name(slot) for slot in places]
    # Named only where it is not what the engine would take by itself: with a name it leaves this computer's tuned settings
    # aside and stops where it could have taken another one.
    fallback = {slot['id']: slot['fallback'] for slot in resolve.spec_of(data, stack)['slots'] if slot['id'] in places}
    usual = [next((i.split('/')[-1] for i in fallback.get(slot, ()) if resolve.usable(data, i, machine) is None), None) for slot in places]
    asked = '' if both == usual or None in both else '/'.join(both)
    quick = any(data['pieces'].get(row['id'], {}).get('download') == 'fast' for row in used.values())
    return dict(two_pass=bool(sampler.get('two_pass')), base_steps=sampler['steps'], refine_steps=sampler.get('refine_steps', 3),
                upscale_factor='%g' % sampler.get('upscale', 2), step_cache=name('step_cache') or 'none',
                fast_mode='fast2' if quick else 'none', attention=asked)


def any_machine(data):
    """A computer that has not been looked at yet: it can use every piece an installation brings, so none is called useless
    before that is known, and none is shown that then goes away."""
    machine = dict(vendor=[], arch=[], installed=[], kernels=[])
    for piece in data['pieces'].values():
        for name, allowed in dict(piece.get('needs_machine', {}), kernels=[piece['needs_kernel']] if 'needs_kernel' in piece and not piece.get('kernel_not_shipped') else []).items():
            machine[name] += [value for value in allowed if value not in machine[name]]
    return machine


LATE = 30.          # seconds after which a computer that has not answered is said to be so; an answer still counts when it comes


class Page:
    """`queue`: a model_store.Store of the installation; `wake()` starts its downloader; `room()`: the bytes a download may
    still take on its disk; `links`: an accel_link.Links, None where a piece cannot be added with a link."""

    def __init__(self, folder, data=None, queue=None, wake=None, version=None, clock=time.monotonic, room=None, links=None):
        self.room, self.links, self.link, self.looks = room, links, None, 0
        self.wishes = None              # [(row of the shown code, whether it is ticked)], the last one said last
        self.clock = clock
        self.data = dict(data or read.load())
        self.data['pieces'] = dict(self.data['pieces'])
        self.sets, self.queue, self.wake, self.version = accel_sets.Sets(folder), queue, wake, version
        self.bench = self.machine = self.seconds = self.shown = self.removed = self.removed_from = self.before = None
        self.problem = self.failure = None
        self.kept = self._read()
        if self.links is not None:
            self.data['pieces'].update(accel_link.readable(self.data, self.kept.get('added')))
        # Asking the installation takes seconds: until it answers, the computer is taken to be what it was the last time.
        # The very first time, one that can use everything: the page can be looked through and changed, but not used yet.
        last = self.sets.remembered()
        self.known = bool(last)
        self.machine = last['machine'] if last else any_machine(self.data)
        self.check()
        self._start()
        if last:
            self._estimate(dict(machine=last.get('estimate'), records=[]))

    # ---- what is kept ------------------------------------------------------------------------------------------
    def _read(self):
        try:
            self.problem = None
            return self.sets.read()
        except OSError:
            self.problem = 'not_readable'
            return getattr(self, 'kept', None) or dict(using=None, sets=[], ask=dict(accel_sets.ASK))

    def _keep(self, change, *arguments, **named):
        """(what `change` returned, whether it was kept)."""
        try:
            answer = change(*arguments, **named)
        except OSError:
            self._tell('not_saved')
            return None, False
        self.kept = self._read()
        return answer, True

    def _tell(self, code, **more):
        if self.bench is not None:
            self.bench.tell(code, **more)

    def failed(self):
        self._tell('not_done')

    # ---- what the installation says ----------------------------------------------------------------------------
    def check(self):
        """The computer is being asked, for the first time or again."""
        self.asked, self.unread, self.told = self.clock(), False, False

    def checking(self):
        """None once there is what the page needs, 'reading' until then, 'failed' when it could not be had or takes too long."""
        if self.known and (self.told or self.seconds is not None):
            return None
        return 'failed' if self.unread or self.clock() - self.asked >= LATE else 'reading'

    def fact(self, answer):
        """One line of accel_facts."""
        if answer.get('machine'):
            self.known = True
            if any(self.machine.get(name) != answer['machine'].get(name) for name in ('vendor', 'arch')):
                self.seconds = None                           # those were another card's
            if self.machine != answer['machine']:             # another card, or something was installed since
                self.machine, before = answer['machine'], self.bench
                self._start()
                if not before.alike(before.stack, before.using):
                    self.bench.stack, self.bench.past, self.bench.later, self.bench.origin = before.stack, before.past, before.later, before.origin
        elif 'machine' in answer:
            self.failure, self.unread = answer.get('error') or 'unknown', True
        self.told = self.told or 'estimate' in answer
        if answer.get('estimate'):
            self._estimate(answer['estimate'])
            try:
                if self.known:
                    self.sets.remember(self.machine, answer['estimate']['machine'])
            except OSError:
                pass                    # it is asked again anyway

    def _estimate(self, said):
        if said['machine']:
            self.seconds = Seconds(said['machine'], said['records'], self.version)

    def _start(self):
        using = (self.kept['using'] or {}).get('stack')
        self.bench = Bench(self.data, self.machine, using=using, seconds=self._time, missing=self._missing)
        if self.known and self.kept.get('wanted') and self.wake is not None:
            self.wake()             # the launcher was closed while a stack waited for its files

    def _time(self, plan):
        return self.seconds(plan, self.kept['ask']) if self.seconds is not None else None

    def _rows(self):
        """{piece id: its row in the queue} of the pieces that are a download of their own."""
        if self.queue is None:
            return {}
        try:
            rows = self.queue.table()['models']
        except OSError:
            return {}
        return {identity: row for identity, piece in self.data['pieces'].items() if 'download' in piece or 'source' in piece
                for row in rows if (row['id'] == accel_link.row_id(piece) if 'source' in piece else row['kind'] == piece['download'])}

    def _missing(self, stack):
        rows = self._rows() if self.rows is None else self.rows
        lacks = {entry['id']: max(0, rows[entry['id']]['bytes'] - rows[entry['id']]['have_bytes']) for entry in stack
                 if entry['id'] in rows and rows[entry['id']]['state'] != 'ready'}
        # One that was added has no row until it is to be used.
        added = {entry['id']: self.data['pieces'].get(entry['id'], {}).get('source') for entry in stack if entry['id'] not in rows}
        return dict(lacks, **{identity: source['bytes'] for identity, source in added.items() if source})

    rows = None         # the queue as this view reads it, once for all of its figures

    # ---- the page's actions ------------------------------------------------------------------------------------
    def act(self, name, *arguments):
        """An action on the stack itself: put, take, tune, adjust, undo, redo."""
        if name not in ('put', 'take', 'tune', 'adjust', 'undo', 'redo'):
            raise ValueError(name)
        if name == 'undo' and self._just_removed():
            return self.restore()       # the last thing done was deleting a set
        done = self.bench is not None and getattr(self.bench, name)(*arguments)
        if done and not self.kept.get('hinted'):
            self.hinted()               # whoever changed something needs no hint
        return done

    def options(self, slot, planned=False):
        self.rows = self._rows()
        try:
            return self.bench.options(slot, planned) if self.bench is not None and slot in self.bench.slots else []
        finally:
            self.rows = None

    def look(self, slot, identity, places=None):
        return self.bench.look(slot, identity, places) if self.bench is not None else None

    @property
    def editing(self):
        """The saved set the page's stack was taken from."""
        return (self.bench and self.bench.origin or (None, ''))[0]

    @property
    def code_name(self):
        """What the set of a code put on is called there."""
        return (self.bench and self.bench.origin or (None, ''))[1]

    def _set(self, uid):
        """The stack of a set, ready-made or saved; None when there is none."""
        if uid in SETS:
            return self.bench.ready_made(uid) or None
        return next((row['stack'] for row in self.kept['sets'] if row['uid'] == uid), None)

    def wear(self, uid):
        stack = self._set(uid) if self.bench is not None else None
        if not stack:
            return False
        return self.bench.wear(stack, origin=(None if uid in SETS else uid, ''))

    def save(self, name=''):
        """Keep the stack on the page as a new set; one from a code keeps the name it came with."""
        made = self._save(self.code_name or name, self.bench.stack) if self.bench is not None else None
        if made:
            self.bench.origin = made, ''
        return made

    def _just_removed(self):
        """Whether nothing was changed or saved since a set was deleted."""
        return self.removed is not None and self.bench is not None and self.bench.stack is self.removed_from

    def _save(self, name, stack):
        row, kept = self._keep(self.sets.keep, name, stack)
        if kept and row is None:
            self._tell('sets_full', most=accel_sets.SETS)
        if row:
            self.removed_from = None
        return row['uid'] if row else None

    def rename(self, uid, name):
        return bool(self._keep(self.sets.rename, uid, name)[0])

    def renew(self, uid):
        """The page's stack in the place of what the set held; restore() gives it back."""
        old = self._set(uid) if self.bench is not None and uid not in SETS else None
        if not old or not self._keep(self.sets.update, uid, self.bench.stack)[0]:
            return False
        self.removed, self.removed_from = (self.sets.update, uid, old), self.bench.stack
        return True

    def remove(self, uid):
        gone, kept = self._keep(self.sets.remove, uid)
        if gone:
            self.removed, self.removed_from = (self.sets.put_back, *gone), self.bench.stack if self.bench is not None else None
        return kept and bool(gone)

    def restore(self):
        if self.removed is None:
            return False
        kept = self._keep(*self.removed)[1]
        if kept:
            if self.removed[0] == self.sets.add:
                self._take_in(self.removed[1]['piece'])
            self.removed = self.removed_from = None
        return kept

    def ask(self, seconds, ratio, pixels):
        return self._keep(self.sets.ask, seconds=seconds, ratio=ratio, pixels=pixels)[1]

    # ---- a link ------------------------------------------------------------------------------------------------
    def later(self, work, name):
        """Do `work` and hand what it returns to the method `name`. launcher_accel does it on a thread: a site takes seconds."""
        getattr(self, name)(work())

    def look_link(self, address):
        """What a link holds, as view()['link']. Nothing is downloaded or changed."""
        address = str(address).strip()[:2000]
        if self.links is None or not address:
            return False
        self.looks += 1
        number, self.link = self.looks, dict(state='looking', address=address)
        self.later(lambda: (number, address, self._looked(address)), 'link_looked')
        return True

    def _looked(self, address):
        from .lora_add import AddError
        try:
            found = self.links.look(address)
            return dict(reason='not_repo') if found['kind'] != 'repo' else found
        except AddError as error:
            return dict(reason=error.reason)
        except Exception:               # noqa: BLE001 - whatever a site answers, the page goes on
            logging.exception('[FreeVideo] A link could not be looked at')
            return dict(reason='failed')

    def link_looked(self, answer):
        number, address, found = answer
        if number != self.looks or self.link is None:
            return False                # closed since, or another link was asked for
        rows = accel_link.rows(found) if 'files' in found else []
        if not rows:
            self.link = dict(state='failed', address=address, reason=found.get('reason') or 'nothing')
            return True
        able = [row['file'] for row in rows if row['can']]
        self.found = found
        self.link = dict(state='found', address=address, repo=found['repo'], host=found['host'], license=found['license'].get('name'), rows=rows,
                         chosen=found['chosen'] if found['chosen'] in able else able[0] if able else None)
        return True

    def choose_link(self, file):
        if self.link is None or not any(row['file'] == file and row['can'] for row in self.link.get('rows', ())):
            return False
        self.link = dict(self.link, chosen=file)
        return True

    def close_link(self):
        self.link = None

    def add_link(self):
        """The chosen file as one more piece, put on. Its id, or None. It is downloaded with the rest when the set is used."""
        if self.bench is None or self.link is None or not self.link.get('chosen'):
            return None
        try:
            made = accel_link.piece(self.data, self.found, self.link['chosen'])
        except (KeyError, StopIteration, ValueError):
            logging.exception('[FreeVideo] A piece could not be made of a link')
            self._tell('not_done')
            return None
        if made['id'] in self.data['pieces']:       # on the list already: it is only put on
            self.link = None
            if not self.bench._here(made['id']):
                self.bench.put(accel_link.SLOT, made['id'])
            return made['id']
        if not self._keep(self.sets.add, dict(piece=made, public=self.found['public'], official=self.found['official']))[1]:
            return None
        self._take_in(made)
        self.link = None
        self.bench.put(accel_link.SLOT, made['id'])
        self.bench.said['items'] = [dict(code='added', name=made['show']['name'])]
        self.removed, self.removed_from = (self._not_added, made['id'], self.bench.stack), None
        return made['id']

    def _not_added(self, identity, stack):
        """restore() right after add_link(): the stack as it was, and the piece off the list again. Nothing once anything else was done."""
        if self._in_use(identity):
            self._tell('added_in_use')
        elif self.bench.stack is stack:
            self.bench.undo()
            self.sets.drop(identity)
            self._leave(identity)

    def _in_use(self, identity):
        """Whether what is in use, what waits to be, or a saved set has this piece."""
        return self._holds(identity, self.bench.using, (self.kept.get('wanted') or {}).get('stack'), *(kept['stack'] for kept in self.kept['sets']))

    @staticmethod
    def _holds(identity, *stacks):
        return any(entry['id'] == identity for stack in stacks for entry in stack or [])

    def _leave(self, identity):
        del self.data['pieces'][identity]
        self.bench.past = [step for step in self.bench.past if not self._holds(identity, step[0])]
        self.bench.later = []
        self.bench.forget()

    def _link(self):
        """What was found, and which of it the page has: `had` is 'used', 'on' (put on), 'listed' or None."""
        if self.link is None or 'rows' not in self.link:
            return self.link
        def had(identity):
            return None if identity not in self.data['pieces'] else 'used' if self._holds(identity, self.bench.using) and self.bench._here(identity) \
                else 'on' if self.bench._here(identity) else 'listed'
        return dict(self.link, rows=[dict(row, had=had(row['id'])) for row in self.link['rows']])

    def _take_in(self, made):
        self.data['pieces'][made['id']] = made
        self.bench.forget()

    def drop_added(self, identity):
        """Take an added piece off the list; its file stays. restore() brings it back."""
        row = next((row for row in self.kept.get('added') or [] if row['piece']['id'] == identity), None)
        if row is None or self.bench is None:
            return False
        if self._in_use(identity):
            self._tell('added_in_use')
            return False
        if self.bench._here(identity):          # one must stand there: the recommended one
            self.bench.put(accel_link.SLOT, next(entry['id'] for entry in self.bench.ready_made(SETS[0]) if entry['slot'] == accel_link.SLOT))
        if not self._keep(self.sets.drop, identity)[1]:
            return False
        self._leave(identity)
        self.bench._say([dict(code='dropped', name=row['piece']['show']['name'])])
        self.removed, self.removed_from = (self.sets.add, row), self.bench.stack
        return True

    # ---- a code ------------------------------------------------------------------------------------------------
    def code(self, uid=None, with_name=True):
        """{text, left_out} of a set, or of the stack on the page without a name."""
        if self.bench is None:
            return None
        stack = self._set(uid) if uid else self.bench.stack
        name = next((row['name'] for row in self.kept['sets'] if row['uid'] == uid), '') if with_name else ''
        if not stack:
            return None
        try:
            text, left = accel_code.write(self.data, stack, name)
        except accel_code.Bad as error:
            self._tell('code_' + error.reason)
            return None
        return dict(text=text, left_out=left)

    def try_code(self, text):
        """Look at a code that is still being written: only a whole one is shown, and nothing is said of any other."""
        self.shown, self.wishes = None, None
        try:
            found = accel_code.scan(self.data, text)
        except accel_code.Bad:
            return False
        self.shown = found if found['stack'] else None
        return self.shown is not None

    def tick_code(self, index, on):
        """Whether one row of the shown code is to be put on with the others. What cannot be used beside it loses its tick."""
        if self.shown is None or self.bench is None:
            return False
        rows, _, _ = self._code_rows()
        if not any(row['index'] == index and row['can'] for row in rows):
            return False
        self.wishes = [wish for wish in self.wishes if wish[0] != index] + [(index, bool(on))]
        return True

    def _code_rows(self):
        """(rows, same, the stack they make): Bench.apart() with `ticked` in each row, always what really goes on, and `against`: the
        ticked one that a row cannot be used beside."""
        stack = self.shown['stack']
        rows, same = self.bench.apart(stack)
        can = [row for row in rows if row['can']]
        if self.wishes is None:
            self.wishes = [(row['index'], True) for row in can]
        made = self.bench.join(stack, self.wishes)
        worn = self.bench.worn_of(can, made)
        self.wishes = [(index, index in worn) for index, _ in self.wishes]
        for row in rows:
            row.update(ticked=row['can'] and row['index'] in worn, against=None)
        for row in can:
            if row['ticked'] is not row['gone']:
                continue                # it is on, or is asked to stay
            other = self.bench.join(stack, [wish for wish in self.wishes if wish[0] != row['index']] + [(row['index'], not row['gone'])])
            after = self.bench.worn_of(can, other)
            row['against'] = next((one['name'] for one in can if one is not row and (one['index'] in worn) is not one['gone']
                                   and (one['index'] in after) is one['gone']), None)
        return rows, same, made

    def read_code(self, text):
        """Look at a code: nothing is changed or fetched."""
        self.shown, self.wishes = None, None
        try:
            found = accel_code.scan(self.data, text)
        except accel_code.Bad as error:
            self._tell('code_' + error.reason)
            return False
        if not found['stack']:
            self._tell('code_newer' if found['newer'] else 'code_bad')
            return False
        self.shown = found
        return True

    def wear_code(self):
        if self.shown is None or self.bench is None:
            return False
        rows, _, made = self._code_rows()
        chosen = [row for row in rows if row['ticked']]
        if not chosen:
            return False
        if len(chosen) < len(rows):         # some of it on what is here: not that set, so neither its name
            said = []
            self.bench.join(self.shown['stack'], self.wishes, said)
            self.bench.wear(made, origin=(self.editing, ''))
            self.bench.said['items'] = [dict(code='some_worn', n=len(chosen))] + said
            return True
        self.bench.wear(self.shown['stack'], origin=(None, self.shown['name']))
        self.bench.said['items'] = [dict(code='code_worn', name=self.shown['name'])]
        return True

    def save_code(self, name=None):
        if self.shown is None:
            return None
        return self._save(self.shown['name'] if name is None else name, self.shown['stack'])

    def take_from_code(self, index):
        """Only one piece of the code's stack, put on as if chosen on the page."""
        rows = self._shown_rows()
        if self.bench is None or not 0 <= index < len(rows):
            return False
        row = rows[index]
        return self.bench.put(row['slots'][0], row['id'], row['slots'], row['settings'])

    def close_code(self):
        self.shown = None

    def _shown_rows(self):
        return Bench.together(self.shown['stack']) if self.shown is not None else []

    # ---- using it ----------------------------------------------------------------------------------------------
    def use(self):
        """Make the next videos with the stack on the page, once everything it needs is here."""
        view = self.view().get('apply')
        if view is None or not self.known and self.checking() == 'reading' or view['state'] not in ('ready', 'download', 'paused', 'failed'):
            return False
        if view['short']:
            return False                # worked out again just now: the disk has no room, and nothing is begun
        stack = self.bench.stack
        if view['state'] == 'ready':
            before = self._read().get('using') or {}
            kept = self._keep(self.sets.use, None if self.bench.alike(stack, self.bench.ready_made(SETS[0])) else stack)[1]
            if kept:
                self.before = dict(stack=before.get('stack'), using=self.bench.using)
                self.bench.using = [dict(entry) for entry in stack]
            return kept
        from .model_store import LIVE, ModelError
        lacks = self._missing(stack)
        if not self._begin(lacks):
            return False
        rows = self._rows()
        rows = [rows[identity] for identity in lacks]
        # One that is on its way already was asked for elsewhere: this page waits for it and does not stop it.
        ours = [row['id'] for row in rows if row['state'] not in LIVE]
        rows_can = {row['id']: row['can'] for row in rows}
        if not self._keep(self.sets.want, stack, [row['id'] for row in rows], ours)[1]:
            return False
        try:
            for identity in ours:
                self.queue.act(identity, 'install' if 'install' in rows_can[identity] else 'resume')
            if self.wake is not None:
                self.wake()
        except (ModelError, OSError) as error:
            self._tell('not_started', why=getattr(error, 'reason', None))
            self._keep(self.sets.want, None)
            return False
        return True

    def _begin(self, lacks):
        """Give what was added with a link its row in the queue."""
        from .lora_add import AddError
        kept = {row['piece']['id']: row for row in self.kept.get('added') or [] if isinstance(row.get('piece'), dict)}
        rows = self._rows()
        try:
            for identity in lacks:
                if identity not in rows and identity in kept:
                    self.links.start(kept[identity])
        except (AddError, OSError) as error:
            self._tell('not_started', why=getattr(error, 'reason', None))
            return False
        return True

    def take_back(self):
        """Use again what was in use before the last use(): it was pressed while a video was being made, and none has used it."""
        before, self.before = self.before, None
        if before is None or not self._keep(self.sets.use, before['stack'])[1]:
            return False
        self.bench.using = before['using']
        return True

    def pause(self):
        """Stop the download for now: what is here stays, and use() goes on with it."""
        wanted, done = self.kept.get('wanted'), False
        for row in self._rows().values() if wanted else ():
            if row['id'] in wanted['ours'] and 'pause' in row['can']:
                self.queue.act(row['id'], 'pause')
                done = True
        return done

    def stop(self):
        """Give up the download for a stack; what is there already stays, and so does the stack in use."""
        wanted = self.kept.get('wanted')
        if not wanted:
            return False
        for row in self._rows().values():
            if row['id'] in wanted['ours'] and 'cancel' in row['can']:
                self.queue.act(row['id'], 'cancel')
        return self._keep(self.sets.want, None)[1]

    def poll(self):
        """Whether anything changed: a stack that waited for its files is taken into use once the last one is here."""
        given_up = self._followed() or self.bench is not None and self.checking() != self.said_checking
        wanted = self.kept.get('wanted')
        if not wanted or self.bench is None:
            return given_up
        rows = [row for row in self._rows().values() if row['id'] in wanted['rows']]
        if len(rows) == len(wanted['rows']) and all(row['state'] == 'ready' for row in rows):
            try:
                self.sets.use(wanted['stack'])
            except OSError:
                if self.unkept != wanted:       # tried again at every look, said once
                    self.unkept = wanted
                    self._tell('not_saved')
                return True
            self.kept, self.unkept = self._read(), None
            self.bench.using = [dict(entry) for entry in wanted['stack']]
        return True

    def _followed(self):
        """Whether what is in use was changed beside this page: a set that failed twice is given up where the videos are made."""
        stamp, before = self.sets.stamp(), self.stamp
        self.stamp = stamp
        if stamp == before or self.bench is None:
            return False
        using, self.kept = self.kept['using'], self._read()
        now = (self.kept['using'] or {}).get('stack')
        if now == (using or {}).get('stack'):
            return False
        self.bench.using = now or self.bench.ready_made('light')
        self.before = None
        return True

    stamp = said_checking = unkept = None

    # ---- what the page shows -----------------------------------------------------------------------------------
    def view(self):
        if self.bench is None:
            return dict(ready=False, failure=self.failure)
        self.rows = self._rows()
        try:
            view = self.bench.view()
            sets = view['sets'] + [dict(id=row['uid'], name=row['name'], own=True, can=True, why=None,
                                        current=self.bench.alike(row['stack'], self.bench.stack),
                                        estimate=self.bench.estimate(row['stack'])) for row in self.kept['sets']]
            shown = None
            if self.shown is not None:
                stack = self.shown['stack']
                shown = dict(name=self.shown['name'], newer=self.shown['newer'], layers=self.bench.layers(stack),
                             estimate=self.bench.estimate(stack), bytes=sum(self._missing(stack).values()),
                             current=self.bench.alike(stack, self.bench.stack))
                rows, same, made = self._code_rows()
                chosen = [row for row in rows if row['ticked']]
                made = self.shown['stack'] if len(chosen) == len(rows) else made
                shown.update(rows=rows, same=same, picked=len(chosen),
                             made=dict(self.bench.estimate(made), delta=self.bench.gain(made), bytes=sum(self._missing(made).values())))
            self.said_checking = self.checking()
            view.update(ready=True, known=self.known, checking=self.said_checking, failure=self.failure if not self.known else None, sets=sets, ask=self.kept['ask'], loading=self._loading(), code=shown,
                        can_restore=self.removed is not None, problem=self.problem)
            view['in_use'] = next((row['id'] for row in sets if self.bench.alike(self._stack_of(row['id']), self.bench.using)), None)
            view['apply'] = self._apply(view)
            view['can_undo'] = view['can_undo'] or self._just_removed()
            view['hint'] = not self.kept.get('hinted')
            view['editing'] = self.editing if not any(row['current'] for row in sets) and self._set(self.editing) else None
            view['links'], view['link'] = self.links is not None, self._link()
            view['added'] = [identity for identity, piece in self.data['pieces'].items() if 'source' in piece]
            view['measured'] = bool(self.seconds and self.seconds.records)     # this computer's own videos, not its card's table
            return view
        finally:
            self.rows = None

    def _stack_of(self, name):
        own = next((row['stack'] for row in self.kept['sets'] if row['uid'] == name), None)
        return self.bench.ready_made(name) if own is None else own

    def _apply(self, view):
        state = 'cannot' if view['cannot'] else 'same' if view['same'] else 'download' if view['bytes'] else 'ready'
        wanted = self.kept.get('wanted')
        if wanted and state == 'download' and view['loading'] and self.bench.alike(wanted['stack'], self.bench.stack):
            state = view['loading']['state']        # downloading, paused or failed
        elif wanted and state == 'ready' and wanted != self.unkept and self.bench.alike(wanted['stack'], self.bench.stack):
            state = 'changing'      # the last file is here: the next look takes it into use
        wanted, short = view.pop('bytes'), None
        if state in ('download', 'paused', 'failed'):
            # What is here of a download that was stopped needs no room again.
            left = wanted if state == 'download' else max(0, view['loading']['bytes'] - view['loading']['done'])
            short = state == 'failed' and view['loading'].get('short') or self._lacks(left)
        return dict(state=state, reason=view.pop('cannot'), bytes=wanted, waits=view.pop('waits'), same=view.pop('same'), short=short)

    def _lacks(self, wanted):
        """How many bytes the disk lacks for a download, before it starts; None: it has the room, or it is not known."""
        try:
            return max(0, wanted - self.room()) or None if self.room else None
        except OSError:
            return None

    def _loading(self):
        wanted = self.kept.get('wanted')
        rows = [row for row in (self.rows or {}).values() if wanted and row['id'] in wanted['rows']]
        if not rows or all(row['state'] == 'ready' for row in rows):
            return None
        failed = next((row for row in rows if row['state'] == 'failed'), None)
        waits = next((row['reason'] for row in rows if row['reason']), None)
        paused = any(row['state'] == 'paused' for row in rows)
        reason, short = failed['reason'] if failed else waits, None
        if failed and reason == 'disk_space':
            short = self._short(failed['id'])
            if not short and self.room and not self._lacks(sum(max(0, (row['total'] or row['bytes']) - row['done']) for row in rows)):
                reason = None           # there is room again: it only has to be asked for once more
        return dict(ids=[identity for identity, row in self.rows.items() if row['id'] in wanted['rows']], state='failed' if failed else 'paused' if paused else 'downloading', reason=reason,
                    bytes=sum(row['total'] or row['bytes'] for row in rows), done=sum(row['done'] for row in rows),
                    speed=sum(row['speed'] for row in rows),
                    ours=any(row['id'] in wanted['ours'] for row in rows),      # one asked for elsewhere is not stopped here
                    short=short)

    def _short(self, identity):
        """How many bytes the disk lacks now for what the download said it needs, or None when it did not say."""
        from .disk_space import free_bytes
        try:
            more = self.queue.read()['rows'][identity]['more']
            lacks = [row['need'] - (free_bytes(row['folder']) if row.get('folder') else row['free']) for row in more.get('disks') or [more]]
        except (AttributeError, KeyError, TypeError, OSError):
            return None
        return sum(value for value in lacks if value > 0) or None

    def hinted(self):
        self._keep(self.sets.hinted)
