"""The acceleration page's one worker: joins the stack being put together (accel_bench) with what the installation has
(accel_facts), the estimate, the downloads and what is kept (accel_sets). No window here; launcher_accel.py hands it to QML.

Every method is called from one thread and may take a moment; `view()` is what the page draws.
"""
import json
import logging
import time

from . import accel_code, accel_link, accel_sets
from .accel_bench import SETS, Bench
from .chosen_model import OWN
from .model_providers import Beside
from .schemes import read, resolve

SPARSE = 'attention_view'    # the place of the sparse attention a model of beside_models.json brings
LONG = 15           # seconds: from here on a length that does not fit at once is planned in parts


def in_parts(plan, model):
    """How each part of a video made in parts is made with a set (Bench.plan): the page's one place for it. The engine makes
    them in two passes, and with other steps than those need it takes 8 and 3, or those the acceleration LoRA of `model`
    (chosen_model.runs_of) was made for, and no cache (generation.run). The Fast level's steps are no exception yet."""
    from .comfy_continuation import part_steps
    sampler = plan['sampler']
    if 'steps' not in sampler:
        return plan
    steps, refine, cache, _ = part_steps(sampler['steps'], sampler.get('refine_steps', 3), plan['step_cache'], model['made_for'], model['second'])
    return dict(plan, sampler=dict(sampler, steps=steps, refine_steps=refine, two_pass=True), step_cache=None if cache == 'none' else cache, fast=False)


class Seconds:
    """What a video of the length and size asked for takes on this computer, by its own runs with the same set
    (capabilities.set_seconds); a longer video is the sum of its parts."""

    def __init__(self, machine, records, version=None, models=None):
        self.machine, self.records, self.version, self.models, self._known = machine, records, version, models or {}, {}

    def __call__(self, plan, ask):
        """The seconds; None where no such video can be made, or none was made with this set."""
        return self._all(plan, ask)[0]

    def sure(self, plan, ask):
        """Whether a video exactly like it was made here. The sum of parts never is."""
        return self._all(plan, ask)[1]

    def _all(self, plan, ask):
        return self._once([plan, ask], lambda: self._work_out(plan, ask))

    def _once(self, key, work):
        key = json.dumps(key, sort_keys=True)
        if key not in self._known:
            if len(self._known) > 5000:
                self._known.clear()
            self._known[key] = work()
        return self._known[key]

    def _one(self, plan, size, frames):
        return self._once([plan, size, frames], lambda: self._request(plan, size, frames))

    def model(self, plan):
        """What the runs with this set's model and its acceleration LoRA say of themselves. One that is not here yet has none:
        no folder is called '', and its steps are those its LoRA was made for."""
        said, steps = plan.get('request') or {}, plan['sampler'].get('steps')
        # A set without a model of its own is for the installation's, also where the usual one is another.
        name = said.get('model') or (OWN if OWN in self.models else '')
        return self.models.get(name, {}).get(said.get('model_lora') or '') \
            or dict(cache='', lora=None, made_for=steps if said.get('model') and steps != 8 else None, second=None)

    def _request(self, plan, size, frames):
        """(seconds or None, sure) of one request, None where it cannot be made at once."""
        from .capabilities import set_seconds
        sampler, model = plan['sampler'], self.model(plan)
        try:
            return set_seconds(
                self.machine, self.records, width=size['width'], height=size['height'], frames=frames, steps=sampler['steps'],
                two_pass=bool(sampler.get('two_pass')), refine_steps=sampler.get('refine_steps', 3), step_cache=plan['step_cache'],
                upscale=sampler.get('upscale', 2), version=self.version, made_for=model['made_for'], lora=model['lora'],
                made_with=dict(cache=model['cache'], attention=(plan.get('request') or {}).get('attention') or ''),
                **(dict(fast_mode='fast2') if plan['fast'] else {}))
        except (ValueError, KeyError, TypeError):
            return None         # a count of steps the estimate has no table for

    @staticmethod
    def _size(ask):
        from .capabilities import sizes_for
        return min(sizes_for(ask['ratio']), key=lambda row: abs(row['pixels'] - ask['pixels']))

    def _whole(self, plan, ask):
        from .geometry import geometry
        return None if ask['seconds'] >= 2 * LONG else self._one(plan, self._size(ask), geometry(seconds=ask['seconds'])['frames'])

    def whole(self, plan, ask):
        """Whether the length is made at once; not where it is made in parts, or not at all."""
        return self._whole(plan, ask) is not None

    def fits(self, plan, ask):
        """Whether such a video can be made, at once or in parts."""
        return self._all(plan, ask)[2]

    def _work_out(self, plan, ask):
        """(seconds or None, sure, whether it can be made)"""
        from .chain_plan import PlanError, plan as parts
        from .geometry import geometry
        whole = self._whole(plan, ask)
        if whole is not None:
            return (*whole, True)
        size, part = self._size(ask), in_parts(plan, self.model(plan))
        for longest in range(LONG, 2, -1):
            frames = geometry(seconds=longest)['frames']
            if self._one(part, size, frames) is None:
                continue
            try:
                blocks = parts(ask['seconds'], max_frames=frames, block_seconds=longest if longest < LONG else None)['blocks']
            except PlanError:
                break
            if len(blocks) == 1:
                continue                # at once it does not fit with the set's own steps: shorter ones
            each = [self._one(part, size, block['frames']) for block in blocks]
            if None in each:
                break
            each = [seconds for seconds, _ in each]
            return None if None in each else sum(each), False, True
        return None, False, False


def here(wanted, rows):
    """Whether all that a stack waited for (accel_sets.want) is on this computer, by the `rows` of the download queue."""
    state = {row['id']: row['state'] for row in rows}
    return all(state.get(identity) == 'ready' for identity in wanted['rows'])


def rows_of(data, rows):
    """{piece id: its row} of the pieces that are a download of their own, among the `rows` of the download queue."""
    by_id, found = {row['id']: row for row in rows}, {}
    for identity, piece in data['pieces'].items():
        if 'download' in piece:
            row = next((row for row in rows if row['kind'] == piece['download']), None)
        elif 'package' in piece:
            row = by_id.get(Beside.row_id(piece['package']['model'], piece['package']['name']))
        else:
            row = by_id.get(accel_link.row_id(piece)) if 'source' in piece and not accel_link.local(piece) else None
        if row is not None:
            found[identity] = row
    return found


def as_request(data, stack, machine):
    """What a video's request says for a stack (generation.FIELDS): what the engine works out from it on this computer, so that a
    piece it cannot use is not asked for. The weights are the installation's."""
    got = resolve.resolve(data, stack, machine)
    if got['state'] == 'cannot_run' or any(row['id'].startswith(read.USER) and row['id'] not in data['pieces'] for row in stack):
        return None         # one that was added and is lost is not replaced by another one without a word
    used, sampler = got['used'], got['sampler']
    def name(slot):
        return used[slot + '/1']['id'].split('/')[-1] if slot + '/1' in used else None
    # A model without attention in windows has the one place.
    places = [slot['id'] for slot in resolve.spec_of(data, stack)['slots'] if slot['id'] in ('attention_global', 'attention_window')]
    both = [name(slot) for slot in places]
    # Named only where it is not what the engine would take by itself: with a name it leaves this computer's tuned settings
    # aside and stops where it could have taken another one.
    fallback = {slot['id']: slot['fallback'] for slot in resolve.spec_of(data, stack)['slots'] if slot['id'] in places}
    usual = [next((i.split('/')[-1] for i in fallback.get(slot, ()) if resolve.usable(data, i, machine) is None), None) for slot in places]
    asked = '' if both == usual or None in both else '/'.join(both)
    quick = any(data['pieces'].get(row['id'], {}).get('download') == 'fast' for row in used.values())
    pieces = [data['pieces'][identity] for identity in {row['id'] for row in used.values()} if identity in data['pieces']]
    models = {piece['package']['model'] for piece in pieces if 'package' in piece}
    if len(models) > 1 or models and quick:
        return None                     # one video has one model, and Fast is made for the installation's own
    model = next(iter(models), None)
    return dict(two_pass=bool(sampler.get('two_pass')), base_steps=sampler['steps'], refine_steps=sampler.get('refine_steps', 3),
                upscale_factor='%g' % sampler.get('upscale', 2), step_cache=name('step_cache') or 'none',
                fast_mode='fast2' if quick else 'none', attention=asked,
                **(dict(model=model, model_lora=next((_lora(piece) for piece in pieces if accel_link.SLOT in piece['slots']), ''),
                        model_sparse=any(SPARSE in piece['slots'] for piece in pieces)) if model else {}))


def _lora(piece):
    """The name chosen_model knows the acceleration LoRA of a set by: its package, or the row of one that was added; '' for none."""
    return piece['package']['name'] if 'package' in piece else accel_link.row_id(piece) if 'source' in piece else ''


def any_machine(data):
    """A computer that has not been looked at yet: it can use every piece an installation brings, so none is called useless
    before that is known, and none is shown that then goes away."""
    machine = dict(vendor=[], arch=[], installed=[], kernels=[])
    for piece in data['pieces'].values():
        for name, allowed in dict(piece.get('needs_machine', {}), kernels=[piece['needs_kernel']] if 'needs_kernel' in piece and not piece.get('kernel_not_shipped') else []).items():
            machine[name] += [value for value in allowed if value not in machine[name]]
    return machine


GIVEN_UP = 3.         # seconds a download has to be gone before the stack that waited for it is given up
LATE = 30.          # seconds after which a computer that has not answered is said to be so; an answer still counts when it comes


class Page:
    """`queue`: a model_store.Store of the installation; `wake()` starts its downloader; `room()`: the bytes a download may
    still take on its disk; `links`: an accel_link.Links, None where a piece cannot be added with a link; `places`: a
    beside_places.Places, None where all is saved in the installation."""

    def __init__(self, folder, data=None, queue=None, wake=None, version=None, clock=time.monotonic, room=None, links=None, keep=None, places=None):
        self.places, self.where, self.asks = places, None, 0
        self.room, self.links, self.link, self.looks = room, links, None, 0
        self.keep_running, self.cancelled = keep, None      # keep: starts the downloader again where it ended (model_routes.keep_running)
        self.wishes = None              # [(row of the shown code, whether it is ticked)], the last one said last
        self.clock = clock
        self.data = dict(data or read.load())
        self.data['pieces'] = dict(self.data['pieces'])
        self.sets, self.queue, self.wake, self.version = accel_sets.Sets(folder), queue, wake, version
        self.bench = self.machine = self.seconds = self.shown = self.removed = self.removed_from = self.before = None
        self.problem = self.failure = None
        self.kept = self._read()
        if self.links is not None:
            self.links.sweep()
            self.data['pieces'].update(accel_link.readable(self.data, self.kept.get('added')))
            self._look_files()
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
        """None once there is what the page needs, 'reading' until then, 'failed' when it could not be had or takes too long. What
        was remembered says nothing of the videos made here, so their times are still to come."""
        if self.known and (self.told or self.heard and self.seconds is not None):
            return None
        return 'failed' if self.unread or self.clock() - self.asked >= LATE else 'reading'

    def fact(self, answer):
        """One line of accel_facts."""
        if answer.get('machine'):
            self.known = True
            if any(self.machine.get(name) != answer['machine'].get(name) for name in ('vendor', 'arch')):
                self.seconds, self.heard = None, False        # those were another card's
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
            self.heard = self.heard or bool(answer['estimate']['machine'])
            try:
                if self.known:
                    self.sets.remember(self.machine, answer['estimate']['machine'])
            except OSError:
                pass                    # it is asked again anyway

    def _estimate(self, said):
        if said['machine']:
            self.seconds = Seconds(said['machine'], said['records'], self.version, said.get('models'))

    def _start(self):
        using = (self.kept['using'] or {}).get('stack')
        self.bench = Bench(self.data, self.machine, using=using, seconds=self._time, missing=self._missing, request=lambda stack: as_request(self.data, stack, self.machine),
                           lost=lambda stack: any(entry['id'] in self.lost for entry in stack))

    def _time(self, plan):
        """What such a video takes on this computer, by the videos made here with the same set; None where there is none: a time
        worked out from other sets or other computers is not shown."""
        return self.seconds(plan, self.kept['ask']) if self.seconds is not None else None

    def _sure(self, estimate, stack):
        """Whether an estimate is what exactly such a video took here, not worked out from others made with this set."""
        return None not in (estimate['seconds'], self.seconds) and self.seconds.sure(self.bench.plan(stack), self.kept['ask'])

    def _rows(self):
        """{piece id: its row in the queue} of the pieces that are a download of their own. A file of this computer is none, also
        when the same file was to be downloaded once."""
        if self.queue is None:
            return {}
        try:
            rows = self.queue.table()['models']
        except OSError:
            return {}
        return rows_of(self.data, rows)

    def _needed(self, stack):
        """The rows of the queue a stack still needs."""
        rows = self._rows() if self.rows is None else self.rows
        return [rows[identity] for identity in dict.fromkeys(entry['id'] for entry in stack) if identity in rows and rows[identity]['state'] != 'ready']

    def _missing(self, stack):
        rows = self._rows() if self.rows is None else self.rows
        lacks = {entry['id']: max(0, rows[entry['id']]['bytes'] - rows[entry['id']]['have_bytes']) for entry in stack
                 if entry['id'] in rows and rows[entry['id']]['state'] != 'ready'}
        # One that was added has no row until it is to be used.
        added = {entry['id']: self.data['pieces'][entry['id']].get('source') for entry in stack
                 if entry['id'] not in rows and entry['id'] in self.data['pieces'] and not accel_link.local(self.data['pieces'][entry['id']])}
        return dict(lacks, **{identity: source['bytes'] for identity, source in added.items() if source})

    rows = None         # the queue as this view reads it, once for all of its figures
    lost = frozenset()  # the added pieces that were a file of this computer and whose file is not there now

    def _look_files(self):
        """Look which files of this computer are gone (by their size alone); whether they are others than at the last look."""
        before, pieces = self.lost, self.data['pieces']
        self.lost = frozenset(row['piece']['id'] for row in (self.kept.get('added') or [] if self.links is not None else ())
                              if row['piece']['id'] in pieces and accel_link.local(pieces[row['piece']['id']]) and not self.links.has(row))
        return self.lost != before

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

    def options(self, slot, planned=False, places=None):
        self.rows = self._rows()
        try:
            found = self.bench.options(slot, planned, places) if self.bench is not None and slot in self.bench.slots else []
            for row in found:           # its own time here, where such a video was made with it
                stack, estimate = row.pop('stack'), dict(seconds=row['seconds'], left_out=row['left_out'])
                row.update(sure=row['can'] and self._sure(estimate, stack), first_use=row['can'] and self._first_use(estimate, stack))
            return found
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
        if self.links is None or self.bench is None or not self._links_work() or not address or self._placing():
            return False
        self.looks += 1
        number, self.link = self.looks, dict(state='looking', address=address)
        self.later(lambda: (number, address, self._looked(address)), 'link_looked')
        return True

    def look_file(self, path, again=False):
        """look_link() for a file of this computer: its header, and what it adds up to, are read; nothing is changed. `again`: it
        was asked for because one is gone. When it is the very same file, it is put back in its place at once."""
        if self.links is None or self.bench is None or not self._links_work() or not path or self._placing():
            return False
        self.looks += 1
        number, self.link = self.looks, dict(state='looking', address='', again=again)
        self.later(lambda: (number, '', self._looked(path, self.links.look_file, 'unreadable')), 'link_looked')
        return True

    def _looked(self, address, look=None, unknown='failed'):
        """`unknown`: the reason of what nobody thought of. A file of this computer has no site that did not answer."""
        from .lora_add import AddError
        try:
            found = (look or self.links.look)(address)
            return dict(reason='not_repo') if found['kind'] not in ('repo', 'file') else found
        except AddError as error:
            return dict(reason=error.reason)
        except Exception:               # noqa: BLE001 - whatever a site answers, the page goes on
            logging.exception('[FreeVideo] A link or a file could not be looked at')
            return dict(reason=unknown)

    def link_looked(self, answer):
        number, address, found = answer
        if number != self.looks or self.link is None:
            return False                # closed since, or another link was asked for
        rows = accel_link.rows(found, self.data) if 'files' in found else []
        if not rows:
            self.link = dict(state='failed', address=address, reason=found.get('reason') or 'nothing')
            return True
        able, again = [row['file'] for row in rows if row['can']], self.link.get('again')
        self.found = found
        self.link = dict(state='found', address=address, repo=found['repo'], host=found['host'], license=found['license'].get('name'), rows=rows,
                         lacks=[row['id'] for row in rows if row['id'] in self.data['pieces'] and self._brings(row['id'], found['host'] is None)],
                         chosen=found['chosen'] if found['chosen'] in able else able[0] if able else None)
        if again and any(row['file'] == self.link['chosen'] and self.bench._here(row['id']) for row in rows):
            self.add_link()
        return True

    def choose_link(self, file):
        if self.link is None or not any(row['file'] == file and row['can'] for row in self.link.get('rows', ())):
            return False
        self.link = dict(self.link, chosen=file)
        return True

    def _placing(self):
        """Whether a file is being put into the LoRA folder: until that is over, the field for links holds nothing else."""
        return self.link is not None and self.link['state'] == 'placing'

    def close_link(self):
        if self._placing() and not self.adding.stop():
            return False                # it has its name in the folder by now: it is added after all
        self.link = None
        return True

    def add_link(self):
        """The chosen file as one more piece, put on. Its id, or None. It is downloaded with the rest when the set is used."""
        if self.bench is None or self.link is None or self.link['state'] != 'found' or not self.link.get('chosen'):
            return None
        offered = next(row['id'] for row in self.link['rows'] if row['file'] == self.link['chosen'])
        if not offered.startswith(read.USER):       # it is offered ready to use: that one is put on
            self.link = None
            if not self.bench._here(offered):
                self._put_added(offered)
            return offered
        try:
            made = accel_link.piece(self.data, self.found, self.link['chosen'])
        except (KeyError, StopIteration, ValueError):
            logging.exception('[FreeVideo] A piece could not be made of a link')
            self._tell('not_done')
            return None
        if made['id'] in self.data['pieces'] and not self._brings(made['id'], accel_link.local(made)):      # on the list already: it is only put on
            self.link = None
            if not self.bench._here(made['id']):
                self._put_added(made['id'])
            return made['id']
        kept = dict(piece=made, public=self.found['public'], official=self.found['official'])
        if not accel_link.local(made):
            return self._add(kept)
        # A file of this computer goes into the LoRA folder first; from another disk that takes a while.
        from .accel_file import Adding
        self.looks += 1
        number, found, adding = self.looks, self.found, Adding()
        self.adding, self.link = adding, dict(self.link, state='placing')
        self.later(lambda: (number, kept, self._placed(found, kept, adding)), 'file_placed')
        return None

    def _brings(self, identity, local):
        """Whether adding a piece of the list again brings the file it lacks: from this computer (`local`), for one that was to be
        downloaded or whose file was deleted, or by a download, for one that was a file of this computer and is gone."""
        piece = self.data['pieces'][identity]
        if accel_link.local(piece):
            row = next((row for row in self.kept.get('added') or [] if row['piece']['id'] == identity), None)
            return row is None or not self.links.has(row)
        return local and self._rows().get(identity, {}).get('state') != 'ready'

    def _placed(self, found, kept, adding):
        """Also writes it down, so that it is on the list the next time when the page is left before it is there."""
        from .lora_add import AddError
        try:
            put = self.links.place(found, adding)
        except AddError as error:
            return dict(reason=error.reason)
        except Exception:               # noqa: BLE001
            logging.exception('[FreeVideo] A file of this computer could not be added')
            return dict(reason='unreadable')
        try:
            self.sets.add(dict(kept, **put))
        except OSError:
            return dict(put, kept=False)
        return dict(put, kept=True)

    def file_placed(self, answer):
        """The piece's id once the file is in the folder and the piece is put on; None when it is not."""
        number, kept, given = answer
        if number != self.looks or self.link is None:
            return None                 # given up since: nothing was put into the folder
        if 'reason' in given:
            self.link = dict(state='failed', address='', reason=given['reason'])
            return None
        if not given['kept']:
            self._tell('not_saved')
            self.link = dict(self.link, state='found')
            return None
        self.kept = self._read()
        return self._listed(kept['piece'])

    def _add(self, kept):
        if not self._keep(self.sets.add, kept)[1]:
            self.link = self.link and dict(self.link, state='found')
            return None
        return self._listed(kept['piece'])

    def _listed(self, made):
        """An added piece that was just written down: on the page's list, and put on. Its id."""
        again = made['id'] in self.data['pieces']
        if again and accel_link.local(made):
            self._not_awaited(accel_link.row_id(made))
        self._take_in(made)
        self.link = None
        if again:                       # only where its file is from is new
            if not self.bench._here(made['id']):
                self._put_added(made['id'])
            return made['id']
        if not self._put_added(made['id']):         # it says why; what cannot be used is not kept either
            self.sets.drop(made['id'])
            self.kept = self._read()
            self._leave(made['id'])
            return None
        # The model it brought along and what had to go are said behind it.
        self.bench.said['items'] = [dict(code='added', name=made['show']['name'])] + [
            item for item in self.bench.said['items'] if item['id'] not in (made['id'], None) and item.get('slot') != accel_link.SLOT]
        self.removed, self.removed_from = (self._not_added, made['id'], self.bench.stack), None
        return made['id']

    def _links_work(self):
        """Whether this computer can use the model an added LoRA goes with."""
        model = accel_link.base(self.data)
        return model is None or resolve.usable(self.data, model['id'], self.bench.machine) is None

    def _put_added(self, identity):
        """Put it on, with the model it goes with where the stack has another one."""
        model = accel_link.base(self.data)
        with_model = [('model', model['id'])] if model is not None and not self.bench._here(model['id']) else []
        return self.bench.put_all([*with_model, (accel_link.SLOT, identity)])

    def _not_awaited(self, name):
        """The file of this download is here from elsewhere: a stack that waited for it waits for the others only."""
        wanted = self.kept.get('wanted')
        if not wanted or name not in wanted['rows']:
            return
        from .model_store import ModelError
        try:
            row = next((row for row in self.queue.table()['models'] if row['id'] == name), None)
            if row and name in wanted['ours'] and 'cancel' in row['can']:
                self.queue.act(name, 'cancel')
        except (ModelError, OSError):
            pass                        # it goes on, and finds the file there at its end
        self._keep(self.sets.want, wanted['stack'], *([one for one in wanted[rows] if one != name] for rows in ('rows', 'ours')))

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
        self._look_files()
        self.bench.past = [step for step in self.bench.past if not self._holds(identity, step[0])]
        self.bench.later = []
        self.bench.forget()

    def _link(self):
        """What was found, and which of it the page has: `had` is 'used', 'on' (put on), 'listed' or None. One that lacks its file is
        only listed, so that there is a key to add it with."""
        if self.link is None or 'rows' not in self.link:
            return self.link
        def had(identity):
            return None if identity not in self.data['pieces'] else 'listed' if identity in self.link['lacks'] else 'used' if self._holds(identity, self.bench.using) and self.bench._here(identity) \
                else 'on' if self.bench._here(identity) else 'listed'
        return dict(self.link, rows=[dict(row, had=had(row['id'])) for row in self.link['rows']])

    def _take_in(self, made):
        self.data['pieces'][made['id']] = made
        self._look_files()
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
            usual = next(slot['fallback'] for slot in resolve.spec_of(self.data, self.bench.stack)['slots'] if slot['id'] == accel_link.SLOT)
            light = [entry['id'] for entry in self.bench.ready_made(SETS[0]) if entry['slot'] == accel_link.SLOT]
            if not any(self.bench.put(accel_link.SLOT, other) for other in dict.fromkeys([*light, *usual])
                       if other != identity and self.bench._other_model(self.bench.stack, other) is None):
                return False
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
            text, left = accel_code.write(self.data, stack, name, {row['piece']['id'] for row in self.kept.get('added') or []
                                                                   if row.get('public') is True and not accel_link.local(row['piece'])})
        except accel_code.Bad as error:
            self._tell('code_' + error.reason)
            return None
        return dict(text=text, left_out=left)

    def try_code(self, text):
        """Look at a code that is still being written: only a whole one is shown, and nothing is said of any other."""
        self.close_code()
        try:
            found = accel_code.scan(self.data, text)
        except accel_code.Bad:
            return False
        return self._show_code(found)

    def _show_code(self, found):
        """What a code said, on the page. A piece of it that is in a repository is looked at there just as a pasted link is:
        what a code says of it is only where it is."""
        self.close_code()
        if not found['stack'] or self.bench is None:
            return False
        beside, found['beside'] = found['beside'], []
        self.shown = dict(found, asked=None, taken={}, was={}, base=found['stack'], left=[dict(slot=slot) for slot in found['left']])
        for row in beside:
            identity = next((i for i in self.data['pieces'] if i.startswith(read.USER) and i == read.USER + row['sha256'][:12] and i not in self.lost), None) or read.of_file(self.data, row['sha256'])
            if identity is not None:
                self._came(row, identity)
            elif self.shown['asked'] or self.links is None or not self._links_work():
                self.shown['left'].append(dict(slot=row['slot']))
            else:                       # one place takes such a piece: a code has one of them
                self.looks_of_codes += 1
                number, self.shown['asked'] = self.looks_of_codes, dict(row, name=accel_link.name_of(row['file'], row['repo']))
                self.later(lambda number=number, row=row: (number, self._looked(accel_code.address_of(row))), 'code_looked')
        self._fill()
        return True

    looks_of_codes = 0

    def code_looked(self, answer):
        """The repository of a code's piece has answered: the piece is one of the code's rows, or why it cannot be."""
        number, found = answer
        if self.shown is None or number != self.looks_of_codes or not self.shown['asked']:
            return False                # closed since, or another code is there
        asked, self.shown['asked'] = self.shown['asked'], None
        reason, steps, made = found.get('reason') or 'nothing', None, None        # `reason` is None once there is a piece
        if 'files' in found:
            file = next((row for row in found['files'] if str(row.get('sha256')).startswith(asked['sha256'])), None)
            row = file and next((row for row in accel_link.rows(found, self.data) if row['file'] == file['file']), None)
            reason, steps = ('gone', None) if row is None else ('sign_in', None) if not found['public'] else (row['why'], row['steps'])
            if reason is None:
                try:
                    made = accel_link.piece(self.data, found, row['file'])
                except (KeyError, StopIteration, ValueError):
                    logging.exception('[FreeVideo] A piece could not be made of a code')
                    reason = 'unreadable'
        if made is not None:
            new = made['id'] not in self.data['pieces'] or made['id'] in self.lost
            if new:
                self.shown['was'][made['id']] = self.data['pieces'].get(made['id'])
                self._take_in(made)     # only while the code is looked at, until it is put on (_keep_taken)
                self.shown['taken'][made['id']] = dict(piece=made, public=True, official=found['official'])
            if not self._came(asked, made['id']) and new:
                self._let_go()          # settings that are not this piece's: said as one that is not in the code
        if reason is not None:
            self.shown['left'].append(dict(slot=asked['slot'], name=asked['name'], why=reason, steps=steps))
        self.wishes = None
        self._fill()
        return True

    def _came(self, row, identity):
        entries = accel_code.entries_of(self.data, row, identity)
        if entries is None:
            self.shown['left'].append(dict(slot=row['slot']))
            return False
        self.shown['base'] = self.shown['base'] + entries
        return True

    def _fill(self):
        """The code's stack, whole: where it says nothing of a place, what stands there on the page goes on, or the model's own
        piece where that one does not go with the rest."""
        stack, asked = self.shown['base'], self.shown['asked']
        for slot in [row['slot'] for row in self.shown['left'] + ([asked] if asked else [])]:
            spec = resolve.spec_of(self.data, stack)
            if any(entry['slot'] == slot for entry in stack) or slot not in {one['id'] for one in spec['slots']}:
                continue
            own = [i for i in spec['original'] if slot in self.data['pieces'][i]['slots']]
            for entry in [entry for entry in self.bench.stack if entry['slot'] == slot] + [dict(slot=slot, id=i, by='person') for i in own]:
                got = resolve.fit(self.data, stack, entry, self.bench.machine)
                if not got['notes']:
                    stack = got['stack']
                    break
        self.shown['stack'] = stack

    def _let_go(self):
        """Pieces that were only there to show a code."""
        for identity in self.shown['taken'] if self.shown is not None else ():
            self.data['pieces'].pop(identity, None)
            if self.shown['was'].get(identity):
                self.data['pieces'][identity] = self.shown['was'][identity]     # on the list before, its file gone
        if self.shown is not None and self.shown['taken']:
            self.shown['taken'] = {}
            self._look_files()
            self.bench.forget()

    def _keep_taken(self, stack):
        """Those that `stack` has go on the page's list, as an added link does; False when that could not be written down."""
        for identity, kept in list(self.shown['taken'].items()):
            if any(entry['id'] == identity for entry in stack):
                if not self._keep(self.sets.add, kept)[1]:
                    return False
                del self.shown['taken'][identity]
        return True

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
        self.close_code()
        try:
            found = accel_code.scan(self.data, text)
        except accel_code.Bad as error:
            self._tell('code_' + error.reason)
            return False
        if not self._show_code(found):
            self._tell('code_newer' if found['newer'] else 'code_bad')
            return False
        return True

    def wear_code(self):
        if self.shown is None or self.bench is None or self.shown['asked']:
            return False
        rows, _, made = self._code_rows()
        chosen = [row for row in rows if row['ticked']]
        if not chosen or not self._keep_taken(self.shown['stack'] if len(chosen) == len(rows) else made):
            return False
        if len(chosen) < len(rows):         # some of it on what is here: not that set, so neither its name
            said = []
            self.bench.join(self.shown['stack'], self.wishes, said)
            self.bench.wear(made, origin=(self.editing, ''))
            self.bench.said['items'] = [dict(code='some_worn', n=len(chosen))] + said
            return True
        self.bench.wear(self.shown['stack'], origin=(None, self.shown['name']))
        self.bench.said['items'] = [dict(code='code_worn', name=self.shown['name'])]
        if self.shown['newer']:             # said under the code too, but the key may be pressed before that is read
            self.bench.said['items'].append(dict(code='left_newer', n=self.shown['newer']))
        return True

    def save_code(self, name=None):
        if self.shown is None or self.shown['asked'] or not self._keep_taken(self.shown['stack']):
            return None
        return self._save(self.shown['name'] if name is None else name, self.shown['stack'])

    def take_from_code(self, index):
        """Only one piece of the code's stack, put on as if chosen on the page."""
        rows = self._shown_rows()
        if self.bench is None or not 0 <= index < len(rows):
            return False
        row = rows[index]
        if not self._keep_taken([row]):
            return False
        return self.bench.put(row['slots'][0], row['id'], row['slots'], row['settings'])

    def close_code(self):
        self._let_go()
        self.shown = self.wishes = None

    def _shown_rows(self):
        return Bench.together(self.shown['stack']) if self.shown is not None else []

    # ---- where new models are saved ----------------------------------------------------------------------------
    def look_places(self):
        """The disks of this computer with their free space, as view()['where']. Nothing is made or changed."""
        if self.places is None or self.bench is None or self.where is None and not self.view()['apply']['elsewhere']:
            return False
        self.asks += 1
        number, self.where = self.asks, dict(self.where or dict(rows=[], other=None, chosen=None), looking=True)
        self.later(lambda: (number, self._asked_places(self.places.rows)), 'places_looked')
        return True

    @staticmethod
    def _asked_places(ask, *arguments):
        try:
            return ask(*arguments)
        except Exception:               # noqa: BLE001 - whatever a disk answers, the page goes on
            logging.exception('[FreeVideo] The disks of this computer could not be looked at')
            return None

    def places_looked(self, answer):
        number, rows = answer
        if number != self.asks or self.where is None:
            return False                # closed since
        self.where = dict(self.where, looking=False, rows=rows or [])
        shown = self._where()
        if not any(row['path'] == shown['chosen'] and row['enough'] for row in shown['rows']):
            able = [row for row in shown['rows'] if row['enough']]
            self.where['chosen'] = max(able, key=lambda row: row['free'])['path'] if able else None
        return True

    def other_place(self, path):
        """A folder the person chose, as one more row."""
        if self.where is None or not path:
            return False
        self.later(lambda: (self.asks, self._asked_places(self.places.one, path)), 'other_looked')
        return True

    def other_looked(self, answer):
        number, row = answer
        if number != self.asks or self.where is None or row is None:
            return False
        self.where = dict(self.where, other=row, chosen=self.where['chosen'] if row['problem'] else row['path'])
        return True

    def choose_place(self, path):
        if self.where is None or not any(row['path'] == path and not row['problem'] for row in self._where()['rows']):
            return False
        self.where = dict(self.where, chosen=path)
        return True

    def close_places(self):
        self.where = None
        self.asks += 1
        return True

    def save_there(self):
        """Save new models in the chosen place from now on, and use() the set: what it lacks is downloaded there."""
        row = next((row for row in self._where()['rows'] if row['path'] == self.where['chosen']), None) if self.where else None
        if row is None or not row['enough']:
            return False
        pieces = {entry['id']: self.data['pieces'][entry['id']].get('package') for entry in self.bench.stack if entry['id'] in self.data['pieces']}
        lacks = {row['id'] for row in self._movable() if row.get('fresh', 1)}       # what is only waiting for a disk with something it needs is here
        again = {(about['model'], about['name']) for about in pieces.values() if about and Beside.row_id(about['model'], about['name']) in lacks}
        from .beside_install import Stopped
        from .model_store import LIVE
        try:
            self.places.choose(row['path'], row['name'], again)
        except Stopped as error:
            self._tell('not_started', why=error.reason)
            return False
        except OSError:                 # it said it could be written to
            logging.exception('[FreeVideo] No folder for the models could be made')
            for key in ('rows', 'other'):
                rows = self.where[key] if key == 'rows' else [self.where[key]] if self.where[key] else []
                for each in rows:
                    if each['path'] == row['path']:
                        each['problem'] = 'read-only'
            self.where = dict(self.where, chosen=None)
            return False
        self.close_places()
        if self.view()['apply']['state'] == 'downloading' and not any(row['state'] in LIVE for row in self._needed(self.bench.stack)):
            self._keep(self.sets.want, None)        # it waited for what came and went away with its disk: asked for anew
        return self.use()

    def _movable(self):
        """The rows the page's stack lacks that can be saved elsewhere; none while one of them is being fetched."""
        rows = [row for row in self._needed(self.bench.stack) if row['kind'] == Beside.kind] if self.places is not None else []
        return [] if any(row['state'] in ('downloading', 'checking') for row in rows) else rows       # one that is queued may wait for one that failed

    @staticmethod
    def _to_write(row, goes_on):
        """What is still written of a row; `goes_on`: of a download that was begun and stopped."""
        return (max(0, (row['total'] or row['bytes']) - row['done']) if goes_on else max(0, row['bytes'] - row['have_bytes'])) + row.get('made', 0)

    def _where(self):
        """The places with whether what the stack lacks fits there: `enough`, by the free space the installer asks for."""
        if self.where is None:
            return None
        rows, stay = self._movable(), sum(self._to_write(row, False) for row in self._needed(self.bench.stack) if row['kind'] != Beside.kind)
        found = []
        for row in [*self.where['rows'], *([self.where['other']] if self.where['other'] else [])]:
            # What is begun counts only in the folder it is in.
            size = sum(self._to_write(need, False) if need.get('folder') == row['path'] or not row['path'] and self.places.own(need.get('folder') or '') else need.get('fresh', need['bytes'])
                       for need in rows) + (stay if row['own_disk'] else 0)
            found.append(dict(row, other=row is self.where['other'],
                              enough=not row['problem'] and row['free'] is not None and row['free'] >= self.places.asked(size, row['own_disk'])))
        return dict(looking=self.where['looking'], chosen=self.where['chosen'], rows=found)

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
            waited = self.kept.get('wanted')
            kept = self._keep(self.sets.use, None if self.bench.alike(stack, self.bench.ready_made(SETS[0])) else stack)[1]
            if kept:
                self._give_up(waited)
                self.before = dict(stack=before.get('stack'), using=self.bench.using)
                self.bench.using = [dict(entry) for entry in stack]
            return kept
        from .model_store import LIVE, ModelError
        lacks = self._missing(stack)
        if not self._begin(lacks):
            return False
        rows = self._rows()
        rows = [rows[identity] for identity in lacks]
        # One that is on its way already was asked for elsewhere, or here for the stack before: only the second is this page's to stop.
        waited = self.kept.get('wanted')
        ours = [row['id'] for row in rows if row['state'] not in LIVE]
        earlier = [row['id'] for row in rows if row['state'] in LIVE and waited and row['id'] in waited['ours']]
        rows_can = {row['id']: row['can'] for row in rows}
        if not self._keep(self.sets.want, stack, [row['id'] for row in rows], ours + earlier)[1]:
            return False
        self._give_up(waited, [row['id'] for row in rows])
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
        """Give the acceleration LoRAs that are files of their makers their rows in the queue."""
        from .lora_add import AddError
        kept = {row['piece']['id']: row for row in self.kept.get('added') or [] if isinstance(row.get('piece'), dict)}
        # One that is offered ready to use is fetched just as one a person added is.
        kept.update({identity: dict(piece=piece, public=True, official=True) for identity, piece in self.data['pieces'].items()
                     if 'source' in piece and not identity.startswith(read.USER)})
        rows = self._rows()
        try:
            for identity in lacks:
                if identity not in rows and identity in kept:
                    self.links.start(kept[identity])
        except (AddError, OSError) as error:
            self._tell('not_started', why=getattr(error, 'reason', None))
            return False
        return True

    def _give_up(self, waited, needed=()):
        """Another stack was chosen while this one waited for its files: what this page asked for and nothing needs now is not
        fetched any further. What is there already stays."""
        from .model_store import ModelError
        for row in self._rows().values() if waited else ():
            if row['id'] in waited['ours'] and row['id'] not in needed and 'cancel' in row['can']:
                try:
                    self.queue.act(row['id'], 'cancel')
                except (ModelError, OSError):
                    pass                # it came to its end just now, or goes on and stays unused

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
        found = self.bench is not None and self._look_files()       # a file of this computer went away or came back
        given_up = self._followed() or found or self.bench is not None and self.checking() != self.said_checking \
            or self.bench is not None and (self.said_away or self.places is not None and self.places.any()) and self._away() != self.said_away     # a disk came or went
        wanted = self.kept.get('wanted')
        if not wanted or self.bench is None:
            return given_up
        rows = self._rows()
        if here(wanted, rows.values()):
            try:
                self.sets.arrived(wanted)
            except OSError:
                if self.unkept != wanted:       # tried again at every look, said once
                    self.unkept = wanted
                    self._tell('not_saved')
                return True
            self.unkept = None
            self._followed()
        elif self._cancelled(wanted, rows):
            self._keep(self.sets.want, None)
        elif self.keep_running is not None:
            self.keep_running(list(rows.values()))      # the computer or the downloader stopped while a stack waited for its files
        return True

    def _cancelled(self, wanted, rows):
        """Whether a download this stack waits for was given up elsewhere: nobody fetches it any more. Only once it stood so for a
        moment, as what is to be used is written down just before its download is asked for."""
        if not any(row['state'] == 'absent' and not row.get('away') for row in rows.values() if row['id'] in wanted['rows']):     # one whose disk went away comes back with it
            self.cancelled = None
            return False
        if self.cancelled is None or self.cancelled[0] != wanted:
            self.cancelled = wanted, self.clock()
        return self.clock() - self.cancelled[1] >= GIVEN_UP

    def _followed(self):
        """Whether what is in use was changed beside this page: a set that failed twice is given up where the videos are made."""
        stamp, before = self.sets.stamp(), self.stamp
        self.stamp = stamp
        if stamp == before or self.bench is None:
            return False
        using, waited, self.kept = self.kept['using'], self.kept.get('wanted'), self._read()
        new = self._added_since()
        now = (self.kept['using'] or {}).get('stack')
        if now == (using or {}).get('stack'):
            return new or self.kept.get('wanted') != waited         # its missing files came, and a video took it into use first
        self.bench.using = now or self.bench.ready_made('light')
        self.before = None
        if (using or {}).get('at') in (self.kept.get('given_up') or ()):
            self._tell('set_dropped')
        return True

    def _added_since(self):
        """Take in what was added while this page was not open: a file still on its way when it was left. Whether there was any."""
        if self.links is None or self._placing():
            return False                # the one being added here is taken in at its end
        new = [made for identity, made in accel_link.readable(self.data, self.kept.get('added')).items() if identity not in self.data['pieces']]
        for made in new:
            self._take_in(made)
        return bool(new)

    stamp = said_checking = unkept = adding = said_away = None
    heard = False           # whether the installation has said which videos were made here

    def _first_use(self, estimate, stack):
        """Whether a set without a time has one after its first video. One with a piece no time is kept for has not; and where the
        videos made here could not be read, nobody knows."""
        return estimate['seconds'] is None and not estimate['left_out'] and not self.bench.lost(stack) and self.heard and self.seconds is not None \
            and self.bench.resolved(stack)['state'] != 'cannot_run' and self.seconds.fits(self.bench.plan(stack), self.kept['ask'])

    def _parts(self):
        """The level each part is made at ('light' or 'medium') where the asked length is made in parts and those are not made with
        the set's own steps; else None. With a model of its own every part is made with that one, which is no level."""
        from .tiers import name_for
        stack = self.bench.timed()
        if any('package' in self.bench.data['pieces'].get(entry['id'], {}) for entry in stack):
            return None
        plan, ask = self.bench.plan(stack), self.kept['ask']
        if self.seconds is None or self.bench.resolved(stack)['state'] == 'cannot_run':
            return None                 # nobody knows
        part = in_parts(plan, self.seconds.model(plan))
        if part == plan:
            return None
        if ask['seconds'] < 2 * LONG and (self.seconds.whole(plan, ask) or not self.seconds.fits(plan, ask)):
            return None                 # it is made at once, or not at all
        sampler = part['sampler']
        return name_for(sampler['steps'], True, sampler['refine_steps'], part['step_cache'], upscale=sampler.get('upscale', 2))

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
                kept = {row['slot'] for row in self.shown['left']} | ({self.shown['asked']['slot']} if self.shown['asked'] else set())
                same = [name for name in same if name not in {row['name'] for row in self.bench.layers(stack) if set(row['slots']) <= kept}]
                for row in rows:
                    row['host'] = (self.data['pieces'].get(row['id'], {}).get('source') or {}).get('host') if row['id'].startswith(read.USER) else None
                chosen = [row for row in rows if row['ticked']]
                made = self.shown['stack'] if len(chosen) == len(rows) else made
                estimate = self.bench.estimate(made)
                shown.update(rows=rows, same=same, picked=len(chosen),
                             waits=dict(slot=self.shown['asked']['slot'], name=self.shown['asked']['name']) if self.shown['asked'] else None, left=self.shown['left'],
                             made=dict(estimate, first_use=self._first_use(estimate, made), sure=self._sure(estimate, made), delta=self.bench.gain(made), bytes=sum(self._missing(made).values())))
            for row in view['layers']:
                row['idle'] = self._idle(row['id'])
            self.said_checking = self.checking()
            view.update(ready=True, known=self.known, checking=self.said_checking, failure=self.failure if not self.known else None, sets=sets, ask=self.kept['ask'], loading=self._loading(), code=shown,
                        can_restore=self.removed is not None, problem=self.problem)
            view['in_use'] = next((row['id'] for row in sets if self.bench.alike(self._stack_of(row['id']), self.bench.made_with())), None)
            view['lost'] = sorted(self.lost)
            view['apply'] = self._apply(view)
            view['can_undo'] = view['can_undo'] or self._just_removed()
            view['hint'] = not self.kept.get('hinted')
            view['editing'] = self.editing if not any(row['current'] for row in sets) and self._set(self.editing) else None
            view['where'] = self._where()
            view['links'], view['link'] = self.links is not None and self._links_work(), self._link()
            view['added'] = [identity for identity in self.data['pieces'] if identity.startswith(read.USER)]
            view['parts'] = self._parts()
            view['measured'] = bool(self.seconds and self.seconds.records)     # whether any video of this computer is known at all
            view['first_use'] = self._first_use(view['estimate'], self.bench.timed())
            view['sure'] = self._sure(view['estimate'], self.bench.timed())
            return view
        finally:
            self.rows = None

    def _idle(self, identity):
        """Whether a piece that serves only some lengths does nothing for the video asked for."""
        package = self.data['pieces'].get(identity, {}).get('package')
        if package is None:
            return False
        from .chosen_model import idle
        seconds = self.kept['ask']['seconds']           # a long video is made in parts, whose lengths are not known here
        return idle(package, seconds if seconds < LONG else None, self.bench.resolved(self.bench.stack)['sampler'].get('two_pass'))

    def _stack_of(self, name):
        own = next((row['stack'] for row in self.kept['sets'] if row['uid'] == name), None)
        return self.bench.ready_made(name) if own is None else own

    def _apply(self, view):
        wanted, lost = self.kept.get('wanted'), self.bench.lost(self.bench.stack)
        # Of the set in use, or one whose download goes on, what can be downloaded comes first, then the file only the person can
        # bring. Any other set waits for that file: taken into use without it, it would end the one in use for nothing.
        first = not lost or view['same'] or bool(wanted and view['loading'] and self.bench.alike(wanted['stack'], self.bench.stack))
        # One whose bytes are all here may still not be where it belongs.
        state = 'cannot' if view['cannot'] else 'download' if first and (view['bytes'] or self._needed(self.bench.stack)) else 'lost' if lost else 'same' if view['same'] else 'ready'
        if wanted and state == 'download' and view['loading'] and self.bench.alike(wanted['stack'], self.bench.stack):
            state = view['loading']['state']        # downloading, paused or failed
        elif wanted and state == 'ready' and wanted != self.unkept and self.bench.alike(wanted['stack'], self.bench.stack):
            state = 'changing'      # the last file is here: the next look takes it into use
        wanted, short, elsewhere = view.pop('bytes'), None, False
        self.said_away = self._away()
        if self.said_away and state in ('download', 'paused', 'failed', 'downloading'):
            state, elsewhere = 'away', bool(self._movable())        # it is not missing: nothing is fetched until its disk is back, or another place is chosen
        if state in ('download', 'paused', 'failed'):
            # What is here of a download that was stopped needs no room again.
            goes_on = state != 'download'
            left = max(0, view['loading']['bytes'] - view['loading']['done']) if goes_on else wanted
            rows = self._needed(self.bench.stack)
            all_of_it = left + sum(row.get('made', 0) for row in rows)
            short = state == 'failed' and view['loading'].get('short') or self._lacking(rows, goes_on, all_of_it)
            # Another place helps where all that cannot go there has its room.
            movable = self._movable()
            stays = all_of_it - sum(self._to_write(row, goes_on) for row in movable)
            elsewhere = bool(movable and (short or goes_on and view['loading']['reason'] == 'disk_space') and not (stays > 0 and self._lacks(stays)))
        return dict(state=state, reason=view.pop('cannot'), bytes=wanted, waits=view.pop('waits'), instead=bool(lost and view['same']), same=view.pop('same'), short=short, elsewhere=elsewhere,
                    away=self.said_away['path' if self.said_away['missing'] else 'name'] if state == 'away' else None,
                    missing=state == 'away' and self.said_away['missing'])

    def _away(self):
        """The place that holds something of the page's stack and is not there (beside_places.away); None when all are there."""
        return next((row['away'] for row in self._needed(self.bench.stack) if row.get('away')), None)

    def _lacking(self, rows, goes_on, all_of_it):
        """How many bytes the disks lack for these rows: those that are saved elsewhere by the room there, the rest of
        `all_of_it` by the room beside the installation."""
        far = {}
        for row in rows if self.places is not None else ():
            if row.get('folder') and not self.places.own(row['folder']):
                far[row['folder']] = far.get(row['folder'], 0) + self._to_write(row, goes_on)
        near = all_of_it - sum(far.values())
        return sum(filter(None, [self._lacks(near) if near > 0 or not far else None, *(self._lacks(size, folder) for folder, size in far.items())])) or None

    def _lacks(self, wanted, folder=None):
        """How many bytes the disk lacks for a download, before it starts; None: it has the room, or it is not known."""
        try:
            return max(0, wanted - (self.places.room(folder) if folder else self.room())) or None if self.room else None
        except OSError:
            return None

    def _loading(self):
        wanted = self.kept.get('wanted')
        rows = [row for row in (self.rows or {}).values() if wanted and row['id'] in wanted['rows']]
        if not rows or all(row['state'] == 'ready' for row in rows) or any(row['state'] == 'absent' for row in rows):
            return None             # all here, or one was given up elsewhere (_cancelled)
        failed = next((row for row in rows if row['state'] == 'failed'), None)
        waits = next((row['reason'] for row in rows if row['reason']), None)
        paused = any(row['state'] == 'paused' for row in rows)
        reason, short = failed['reason'] if failed else waits, None
        if failed and reason == 'disk_space':
            short = self._short(failed['id'])
            if not short and self.room and not self._lacking([dict(row, made=0) for row in rows], True, sum(self._to_write(dict(row, made=0), True) for row in rows)):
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
            rows = self._rows() if self.rows is None else self.rows
            if more.get('saved') and any(row['id'] == identity and row.get('folder', more['saved']) != more['saved'] for row in rows.values()):
                return None             # it is saved in another place now
            lacks = [row['need'] - (free_bytes(row['folder']) if row.get('folder') else row['free']) for row in more.get('disks') or [more]]
        except (AttributeError, KeyError, TypeError, OSError):
            return None
        return sum(value for value in lacks if value > 0) or None

    def hinted(self):
        self._keep(self.sets.hinted)
