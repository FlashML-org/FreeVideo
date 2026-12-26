"""The acceleration page's one worker: joins the stack being put together (accel_bench) with what the installation has
(accel_facts), the estimate, the downloads and what is kept (accel_sets). No window here; launcher_accel.py hands it to QML.

Every method is called from one thread and may take a moment; `view()` is what the page draws.
"""
import json
import logging
import time

from . import accel_code, accel_link, accel_sets
from .accel_bench import SETS, Bench
from .model_providers import Beside
from .schemes import read, resolve

SPARSE = 'attention_view'    # the place of the sparse attention a model of beside_models.json brings
LONG = 15           # seconds: from here on a length that does not fit at once is planned in parts


def in_parts(plan):
    """How each part of a video made in parts is made with a set (Bench.plan): the page's one place for it. The engine makes
    them in two passes, and with other steps than those need it takes 8 and 3 and no cache (generation.run). The Fast
    level's steps are no exception yet."""
    from .comfy_continuation import part_steps
    sampler = plan['sampler']
    if 'steps' not in sampler:
        return plan
    steps, refine, cache, _ = part_steps(sampler['steps'], sampler.get('refine_steps', 3), plan['step_cache'])
    return dict(sampler=dict(sampler, steps=steps, refine_steps=refine, two_pass=True), step_cache=None if cache == 'none' else cache, fast=False)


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

    def _request(self, plan, size, frames, own=False):
        """The time of one request; `own`: whether it is that of this computer's own videos of exactly this request."""
        from .capabilities import made_here, request_seconds
        sampler = plan['sampler']
        try:
            return (made_here if own else request_seconds)(
                self.machine, self.records, width=size['width'], height=size['height'], frames=frames, steps=sampler['steps'],
                two_pass=bool(sampler.get('two_pass')), step_cache=plan['step_cache'],
                upscale=sampler.get('upscale', 2), version=self.version, **(dict(fast_mode='fast2') if plan['fast'] else {}))
        except (ValueError, KeyError, TypeError):
            return None         # a count of steps the estimate has no table for

    @staticmethod
    def _size(ask):
        from .capabilities import sizes_for
        return min(sizes_for(ask['ratio']), key=lambda row: abs(row['pixels'] - ask['pixels']))

    def whole(self, plan, ask):
        """The time where the length is made at once; None where it is made in parts, or not at all."""
        from .geometry import geometry
        if ask['seconds'] >= 2 * LONG:
            return None
        return self._one(plan, self._size(ask), geometry(seconds=ask['seconds'])['frames'])

    def made_here(self, plan, ask):
        """Whether the time is what such a video took on this computer. The sum of parts never is."""
        from .geometry import geometry
        if not self.records or self.whole(plan, ask) is None:
            return False
        size, frames = self._size(ask), geometry(seconds=ask['seconds'])['frames']
        key = json.dumps(['own', plan, size, frames], sort_keys=True)
        if key not in self._known:
            self._known[key] = bool(self._request(plan, size, frames, own=True))
        return self._known[key]

    def _work_out(self, plan, ask):
        from .chain_plan import PlanError, plan as parts
        from .geometry import geometry
        whole = self.whole(plan, ask)
        if whole is not None:
            return whole
        size, part = self._size(ask), in_parts(plan)
        for longest in range(LONG, 2, -1):
            frames = geometry(seconds=longest)['frames']
            if self._one(part, size, frames) is None:
                continue
            try:
                blocks = parts(ask['seconds'], max_frames=frames, block_seconds=longest if longest < LONG else None)['blocks']
            except PlanError:
                return None
            if len(blocks) == 1:
                continue                # at once it does not fit with the set's own steps: shorter ones
            each = [self._one(part, size, block['frames']) for block in blocks]
            return None if None in each else sum(each)
        return None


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
            self.links.sweep()
            self.data['pieces'].update(accel_link.readable(self.data, self.kept.get('added'), self.links.has))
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
        if self.links is None or self.bench is None or not self._links_work() or not address or self._placing():
            return False
        self.looks += 1
        number, self.link = self.looks, dict(state='looking', address=address)
        self.later(lambda: (number, address, self._looked(address)), 'link_looked')
        return True

    def look_file(self, path):
        """look_link() for a file of this computer: its header, and what it adds up to, are read; nothing is changed."""
        if self.links is None or self.bench is None or not self._links_work() or not path or self._placing():
            return False
        self.looks += 1
        number, self.link = self.looks, dict(state='looking', address='')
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
        able = [row['file'] for row in rows if row['can']]
        self.found = found
        self.link = dict(state='found', address=address, repo=found['repo'], host=found['host'], license=found['license'].get('name'), rows=rows,
                         lacks=[row['id'] for row in rows if row['id'] in self.data['pieces'] and self._brings(row['id'], found['host'] is None)],
                         chosen=found['chosen'] if found['chosen'] in able else able[0] if able else None)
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
            if not any(self.bench.put(accel_link.SLOT, other) for other in dict.fromkeys([*light, *usual]) if other != identity):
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
        if self.shown['newer']:             # said under the code too, but the key may be pressed before that is read
            self.bench.said['items'].append(dict(code='left_newer', n=self.shown['newer']))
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
        if here(wanted, self._rows().values()):
            try:
                self.sets.arrived(wanted)
            except OSError:
                if self.unkept != wanted:       # tried again at every look, said once
                    self.unkept = wanted
                    self._tell('not_saved')
                return True
            self.unkept = None
            self._followed()
        return True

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
        new = [made for identity, made in accel_link.readable(self.data, self.kept.get('added'), self.links.has).items() if identity not in self.data['pieces']]
        for made in new:
            self._take_in(made)
        return bool(new)

    stamp = said_checking = unkept = adding = None

    def _made_here(self, estimate, stack):
        """Whether an estimate is what this computer took with this very set."""
        return estimate['seconds'] is not None and not estimate['left_out'] and self.seconds is not None \
            and self.seconds.made_here(self.bench.plan(stack), self.kept['ask'])

    def _parts(self):
        """The level each part is made at ('light' or 'medium') where the asked length is made in parts and those are not made with
        the set's own steps; else None. With a model of its own every part is made with that one, which is no level."""
        from .tiers import name_for
        if any('package' in self.bench.data['pieces'].get(entry['id'], {}) for entry in self.bench.stack):
            return None
        plan, ask = self.bench.plan(self.bench.stack), self.kept['ask']
        part = in_parts(plan)
        if part == plan or self.bench.resolved(self.bench.stack)['state'] == 'cannot_run':
            return None
        if ask['seconds'] < 2 * LONG and (self.seconds is None or self.seconds.whole(plan, ask) is not None or self.seconds(plan, ask) is None):
            return None                 # it is made at once, or nobody knows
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
                chosen = [row for row in rows if row['ticked']]
                made = self.shown['stack'] if len(chosen) == len(rows) else made
                estimate = self.bench.estimate(made)
                shown.update(rows=rows, same=same, picked=len(chosen),
                             made=dict(estimate, made_here=self._made_here(estimate, made), delta=self.bench.gain(made), bytes=sum(self._missing(made).values())))
            for row in view['layers']:
                row['idle'] = self._idle(row['id'])
            self.said_checking = self.checking()
            view.update(ready=True, known=self.known, checking=self.said_checking, failure=self.failure if not self.known else None, sets=sets, ask=self.kept['ask'], loading=self._loading(), code=shown,
                        can_restore=self.removed is not None, problem=self.problem)
            view['in_use'] = next((row['id'] for row in sets if self.bench.alike(self._stack_of(row['id']), self.bench.using)), None)
            view['apply'] = self._apply(view)
            view['can_undo'] = view['can_undo'] or self._just_removed()
            view['hint'] = not self.kept.get('hinted')
            view['editing'] = self.editing if not any(row['current'] for row in sets) and self._set(self.editing) else None
            view['links'], view['link'] = self.links is not None and self._links_work(), self._link()
            view['added'] = [identity for identity, piece in self.data['pieces'].items() if 'source' in piece]
            view['parts'] = self._parts()
            view['measured'] = bool(self.seconds and self.seconds.records)     # goes by this computer's own videos, not its card's table alone
            view['made_here'] = self._made_here(view['estimate'], self.bench.stack)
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
        state = 'cannot' if view['cannot'] else 'download' if view['bytes'] else 'same' if view['same'] else 'ready'
        wanted = self.kept.get('wanted')
        if wanted and state == 'download' and view['loading'] and self.bench.alike(wanted['stack'], self.bench.stack):
            state = view['loading']['state']        # downloading, paused or failed
        elif wanted and state == 'ready' and wanted != self.unkept and self.bench.alike(wanted['stack'], self.bench.stack):
            state = 'changing'      # the last file is here: the next look takes it into use
        wanted, short = view.pop('bytes'), None
        if state in ('download', 'paused', 'failed'):
            # What is here of a download that was stopped needs no room again.
            left = wanted if state == 'download' else max(0, view['loading']['bytes'] - view['loading']['done'])
            made = sum(row.get('made', 0) for row in self._needed(self.bench.stack))
            short = state == 'failed' and view['loading'].get('short') or self._lacks(left + made)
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
