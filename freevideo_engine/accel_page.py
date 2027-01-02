"""The acceleration page's one worker: joins the stack being put together (accel_bench) with what the installation has
(accel_facts), the estimate, the downloads and what is kept (accel_sets). No window here; launcher_accel.py hands it to QML.

The page shows one quality level at a time (levels) and changes that one. What is chosen for it is the level's at once, or once
all it needs is downloaded; until then it stays on the page of that level. Which level a video is made with is Create's to choose.

Every method is called from one thread and may take a moment; `view()` is what the page draws.
"""
import copy
import hashlib
import json
import logging
import math
import time

from . import accel_code, accel_link, accel_sets, component_licenses, level_choices, levels, plugin_pieces, video_models
from .accel_bench import SETS, Bench
from . import chosen_video_model as video_model
from .chosen_model import OWN
from .model_providers import Beside, SharedFiles
from .schemes import read, resolve

SPARSE = 'attention_view'    # the place of the sparse attention a model of beside_models.json brings
NEVER = ('kernel', 'machine', 'card_50', 'not_installed', 'not_offered', 'plugin_off', 'plugin_stopped', 'plugin_removed')      # why a piece is not in the list at all (AccelPage.qml, never)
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
                any_first=not (plan.get('request') or {}).get('model'),
                made_with=dict(cache=model['cache'], attention=(plan.get('request') or {}).get('attention') or ''),
                **(dict(fast_mode='fast2') if plan['fast'] else {}))
        except (ValueError, KeyError, TypeError):
            return None         # a count of steps the estimate has no table for

    @staticmethod
    def _size(ask):
        """The shape is not asked for: at one size it hardly changes the number of pixels, and so the time. An earlier version kept one."""
        from .capabilities import sizes_for
        return min(sizes_for('16:9'), key=lambda row: abs(row['pixels'] - ask['pixels']))

    @classmethod
    def first_sizes(cls, ask, factors):
        """{'2': [width, height]}: how large the first pass of such a video is, for each factor it is enlarged by."""
        from .geometry import geometry
        from .two_pass import plan
        size, found = cls._size(ask), {}
        for factor in factors:
            first = plan(geometry(width=size['width'], height=size['height'], seconds=5), scale=factor)['first']
            found[format(factor, 'g')] = [first['width'], first['height']]
        return found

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


class OtherSeconds(Seconds):
    """The same for another video model, from its own videos here (accel_facts.runs_of_others) with as many steps: whatever is asked
    for can be made, and before the first one nobody knows how long it takes. A larger size than the model has (`about`: its row
    in video_models) is made at its largest."""

    def __init__(self, machine, records, about):
        super().__init__(machine, records)
        self.about = about

    def _work_out(self, plan, ask):
        from .video_models import within
        size, found = self._size(ask), []
        width, height = within(self.about, size['width'], size['height'], plan['sampler']['steps'])
        size = dict(width=width, height=height)
        work = size['width'] * size['height'] * ask['seconds']
        for row in self.records:            # the newest first
            ratio = work / row['work'] if row['steps'] == plan['sampler']['steps'] else 0
            if .2 < ratio < 5:
                found.append((abs(math.log(ratio)), row['seconds'] * ratio))
        if not found:
            return None, False, True
        near = min(off for off, _ in found)
        same = [seconds for off, seconds in found if off <= near + .03][:5]
        return sorted(same)[len(same) // 2], near < .05, True

    def _whole(self, plan, ask):
        return None, False


def here(wanted, rows):
    """Whether all that a stack waited for (accel_sets.want) is on this computer, by the `rows` of the download queue."""
    state = {row['id']: row['state'] for row in rows}
    state.setdefault(SharedFiles.row_id, 'ready')       # its row goes once the installation has a model of its own, which came with these files
    return all(state.get(identity) == 'ready' for identity in wanted['rows'])


def _where(error, what):
    """What nobody thought of, for the log: what it was and in which lines. Not its text, which can hold the name of the person's
    file or the address they typed; the log goes into reports."""
    import traceback
    logging.error('[FreeVideo] %s (%s)\n%s', what, type(error).__name__, ''.join(traceback.format_tb(error.__traceback__)))


def rows_of(data, rows):
    """{piece id: its row} of the pieces that are a download of their own, among the `rows` of the download queue."""
    by_id, found = {row['id']: row for row in rows}, {}
    if SharedFiles.row_id in by_id:
        found[SharedFiles.row_id] = by_id[SharedFiles.row_id]       # of no piece: a stack with a model that is installed beside needs it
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
    if got['state'] == 'cannot_run' or any(row['id'].startswith((read.USER, read.PLUGIN)) and row['id'] not in data['pieces'] for row in stack):
        return None         # one that was added and is lost is not replaced by another one without a word
    used, sampler = got['used'], got['sampler']
    def name(slot):
        row = used.get(slot + '/1') or used.get(slot)           # a place that is one for both passes has no number
        identity = row and row['id']
        return identity and (data['pieces'][identity].get('brought') or {}).get('name', identity.split('/')[-1])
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
    family = resolve.spec_of(data, stack).get('family', read.OWN)
    return dict(two_pass=bool(sampler.get('two_pass')), base_steps=sampler['steps'], refine_steps=sampler.get('refine_steps', 3),
                upscale_factor='%g' % sampler.get('upscale', 2), step_cache=name('step_cache') or 'none',
                fast_mode='fast2' if quick else 'none', attention=asked if family == read.OWN else '',
                **({'step_rule': name('step_rule')} if 'step_rule' in used else {}),
                **(dict(model=model, model_lora=next((_lora(piece) for piece in pieces if accel_link.SLOT in piece['slots']), ''),
                        model_sparse=any(SPARSE in piece['slots'] for piece in pieces)) if model else {}),
                # Another video model: which of its pieces are on is all its own program has to know, and whether the level is made with the
                # model's own LoRA for few steps: said by the level, never guessed from the number of steps.
                **(dict(video_model=family, video_options={slot.split('/')[0]: row['id'].split('/')[-1] for slot, row in used.items()
                                                                         if slot.split('/')[0] != 'model'} | ({'lora': True} if sampler.get('lora') else {})) if family != read.OWN else {}))


def _lora(piece):
    """The name chosen_model knows the acceleration LoRA of a set by: its package, or the row of one that was added; '' for none."""
    return piece['package']['name'] if 'package' in piece else accel_link.row_id(piece) if 'source' in piece else ''


def any_machine(data):
    """A computer that has not been looked at yet: it can use every piece an installation brings, so none is called useless
    before that is known, and none is shown that then goes away."""
    machine = dict(vendor=[], arch=[], installed=[], kernels=[])
    for piece in data['pieces'].values():
        for name, allowed in dict(piece.get('needs_machine', {}), kernels=[piece['needs_kernel']] if 'needs_kernel' in piece else []).items():
            machine[name] += [value for value in allowed if value not in machine[name]]
    return machine


GIVEN_UP = 3.         # seconds a download has to be gone before the stack that waited for it is given up, or it is asked for again
NOTHING_LEFT = 2**20        # bytes: a disk with less is full, and even the download queue cannot be written there
LATE = 30.          # seconds after which a computer that has not answered is said to be so; an answer still counts when it comes


class Page:
    """`queue`: a model_store.Store of the installation; `wake()` starts its downloader; `room()`: the bytes a download may
    still take on its disk; `links`: an accel_link.Links, None where a piece cannot be added with a link; `places`: a
    beside_places.Places, None where all is saved in the installation; `words(english, chinese, **more)`: the window's language."""

    def __init__(self, folder, data=None, queue=None, wake=None, version=None, clock=time.monotonic, room=None, links=None, keep=None, places=None, words=None, family=None):
        self.made = dict(queue=queue, wake=wake, version=version, clock=clock, room=room, keep=keep, places=places, words=words)
        self.folder, self.family = folder, family or read.OWN
        if self.family == read.OWN:
            self.own = dict(data=data, links=links)         # what only the usual model has, for when it is chosen again
        self.places, self.where, self.asks = places, None, 0
        self.room, self.links, self.link, self.looks = room, links, None, 0
        self.keep_running, self.cancelled = keep, {}        # keep: starts the downloader again where it ended (model_routes.keep_running)
        self.wishes = None              # [(row of the shown code, whether it is ticked)], the last one said last
        self.wished = None              # the stack those rows were counted on
        self.clock = clock
        self.data = dict(data or self._data_of(self.family))
        self.data['pieces'] = dict(self.data['pieces'])
        self.offered = read.loras()     # whose they are and under which licence, also where a package takes the place of the maker's file
        self.sets, self.queue, self.wake, self.version = accel_sets.Sets(folder, self.family), queue, wake, version
        self.words = words or (lambda english, _chinese, **more: english.format(**more))
        self.bench = self.machine = self.seconds = self.shown = self.removed = self.removed_from = None
        self.level, self.benches = 'light', {}                  # the level on the page; {level: its bench}
        self._look_plugins()            # the data may have been read by a process that belongs to no installation
        self.problem = self.failure = None
        self.kept = self._read()
        if self.links is not None:
            self.links.sweep()
            self.data['pieces'].update(accel_link.readable(self.data, self.kept.get('added')))
            self._look_files()
        # Asking the installation takes seconds: until it answers, the computer is taken to be what it was the last time.
        # The very first time, one that can use everything: the page can be looked through and changed, but not used yet.
        last = self.sets.remembered()
        self.known, self.level = bool(last), last.get('level') or 'light'
        self.machine = last['machine'] if last else any_machine(self.data)
        self.check()
        self._start()
        if last:
            self._estimate(dict(machine=last.get('estimate'), records=[]))

    # ---- another video model -----------------------------------------------------------------------------------
    own = dict(data=None, links=None)

    def turn(self, family):
        """Go over to the page of another video model: its own pieces, levels and downloads. What is known of the computer stays."""
        known = {name: self.__dict__[name] for name in ('machine', 'known', 'told', 'heard', 'unread', 'asked', 'failure') if name in self.__dict__}
        said, level = self.computer, self._level_in(family)
        self.left = {**self.left, self.family: self.level}
        self.__init__(self.folder, **self.made, family=family, **(self.own if family == read.OWN else {}))
        self.__dict__.update(known)
        self.level = level
        self._start()
        if said:
            self._estimate(said)

    def _data_of(self, family):
        """The pieces there are for a model. The launcher's process belongs to no installation: what its plugins bring is read in `folder`."""
        from . import plugin_host, plugin_pieces
        with plugin_host.of(self.folder):
            if family == read.OWN and self.own['data']:
                return plugin_pieces.joined(plugin_pieces.apart(self.own['data']))
            return read.load() if family == read.OWN else video_model.data_of(family)

    def _look_plugins(self):
        """Take in what plugins bring now; whether that is anything else than at the last look: one was turned on, off or removed."""
        from . import plugin_host, plugin_pieces
        with plugin_host.of(self.folder):
            now = plugin_pieces.joined(plugin_pieces.apart(self.data))
        if all(now[part] == self.data[part] for part in ('pieces', 'specs')):
            return False
        for part in ('pieces', 'specs'):            # in place: what stands on this data has it too
            self.data[part].update(now[part])
            for identity in set(self.data[part]) - set(now[part]):
                del self.data[part][identity]
        self._other = None, None
        self._forget()
        came = [row for row in (self.shown or {}).get('brought') or () if resolve.usable(self.data, row['id'], self.machine) is None]
        if came:                    # of the code that is shown: its plugin was put in or turned on beside it
            self.shown['brought'] = [row for row in self.shown['brought'] if row not in came]
            self.shown['left'] = [row for row in self.shown['left'] if (row.get('plugin') or {}).get('id') not in {one['plugin'] for one in came}]
            for row in came:
                self._came(row, row['id'])
            self.wishes = None
            self._fill()
        return True

    left = {}               # {family: the level its page was on}, for coming back to it

    def _level_in(self, family):
        """The level another model is looked at on: the one its page was left on, else the same as here, or where it has no such one what
        levels.level_of says."""
        data = self._data_of(family)
        return self.left.get(family) or levels.level_of(data, family, self.level if self.level in levels.BUILT_IN else 'light')

    def _usual(self):
        return levels.level_of(self.data, self.family, 'light')

    def choose_model(self, family):
        """Look at the page of this model, and make videos with it from now on, on every page. One whose files are still to come is
        only looked at until its download is asked for (use)."""
        row = next((row for row in self._models() if row['family'] == family), None)
        if row is None:
            return False
        if not row['bytes'] and not self._model_is(family):
            return False
        if family != self.family:
            self.turn(family)
        return True

    def _model_is(self, family):
        try:
            video_model.choose(self.folder, family)
        except OSError:
            self._tell('not_saved')
            return False
        self.model_seen = family
        return True

    model_seen = None       # the model in use as this page saw it last: another one since was chosen on another page

    def _of(self, family):
        """(the pieces, a bench, the stack) of another model, on the level that is looked at here."""
        sets = accel_sets.Sets(self.folder, family)
        key = family, sets.stamp(), self._level_in(family), json.dumps(self.machine, sort_keys=True)
        if key != self._other[0]:
            data = self._data_of(family)
            rows = level_choices.choices(data, usable=lambda identity: resolve.usable(data, identity, self.machine))
            known, level = levels.Levels(sets, data, self.machine, rows), self._level_in(family)
            try:
                kept = levels.whole(sets.read())
            except OSError:
                kept = levels.whole(dict(sets=[]))
            waited = kept['waiting'].get(level)
            stack = waited['stack'] if waited else next((row['stack'] for row in kept['sets'] if row['uid'] == level), None)
            ours = levels.level_of(data, family, level if level in levels.BUILT_IN else 'light')
            self._other = key, (data, known.bench, stack or (known.built_in(kept, ours) or ([],))[0])
        return self._other[1]

    _other = None, None

    def _models(self):
        """The video models this computer can run and has or can fetch, as options() lists the pieces of a kind."""
        found = []
        if self.rows is None:
            self._rows()
        for family in video_model.usable(self.machine):
            on = family == self.family
            if not on and family != read.OWN and not video_model.here(self.folder, family) and not any(row['kind'] == family for row in self.table):
                continue
            data, bench, stack = (self.data, self.bench, self.bench.stack) if on else self._of(family)
            identity = next((entry['id'] for entry in stack if entry['slot'] == 'model'), video_model.piece_of(family))
            piece = data['pieces'][identity]
            rows = {} if on else rows_of(data, self.table)
            lacks = {entry['id']: max(0, rows[entry['id']]['bytes'] - rows[entry['id']]['have_bytes']) for entry in stack
                     if entry['id'] in rows and rows[entry['id']]['state'] != 'ready'}
            found.append(dict(id=identity, own=False, name=piece['show']['name'], line=piece['show']['line'], picture=piece['picture'], steps=None, with_model=None,
                              recommended=family == read.OWN, here=['model'] if on else [], places=['model'], can=True, why=None, against=None, lacks=None,
                              delta=None, seconds=self._own_time(data, bench, stack) if family == read.OWN and not on and not lacks else None, goes=bench.goes(stack), left_out=[], bytes=sum(lacks.values()), used=on,
                              instead=None, family=family, sure=False, first_use=False))
        return found

    def _own_time(self, data, bench, stack):
        """What a video takes with the usual model, said beside it while another one is looked at."""
        said = self.computer
        if not said or not said['machine'] or bench.resolved(stack)['state'] == 'cannot_run':
            return None
        plan = dict(bench.plan(stack), request=as_request(data, stack, self.machine))
        return plan['request'] and Seconds(said['machine'], said['records'], self.version, said.get('models'))(plan, self.kept['ask'])

    walked = dict(undo=(), redo=())         # the models there were before this one, and those undo went back from

    def _walk_model(self, name):
        """undo or redo where the last thing done was going over to another model."""
        there, other = self.walked[name], 'redo' if name == 'undo' else 'undo'
        walked = {name: there[:-1], other: (*self.walked[other], self.family)}
        if not self.choose_model(there[-1]):
            return False
        self.walked = walked
        return True

    def _walks_model(self, name):
        bench = self.bench
        return bool(self.walked[name]) and bench is not None and not (bench.past if name == 'undo' else bench.later)

    computer = None         # what estimate_facts said last, for the page of another model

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
                self.machine = answer['machine']
                self._start()
            self._each(self._settle)                              # what was chosen before it was known what computer this is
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
        self.computer = said
        if said['machine']:
            self.seconds = Seconds(said['machine'], said['records'], self.version, said.get('models')) if self.family == read.OWN \
                else OtherSeconds(said['machine'], (said.get('others') or {}).get(self.family) or [], video_models.row(self.family))

    def _start(self):
        """The levels on this computer. What was chosen for one and is not its own yet stays."""
        before, self.benches, self._levels = self.benches, {}, None
        self._move_in()
        for level, old in before.items():
            bench = self._open(level)
            if bench is not None and not old.alike(old.stack, old.using):
                bench.stack, bench.past, bench.later, bench.origin = old.stack, old.past, old.later, old.origin
        self.bench = self._open(self.level)
        if self.bench is None:
            self.level = level = self._usual()
            self.bench = self._open(level) or self.benches.setdefault(level, self._bench(None, level))

    def _bench(self, stack, level):
        bench = Bench(self.data, self.machine, using=stack, seconds=self._time, missing=self._missing, request=lambda stack: as_request(self.data, stack, self.machine),
                     lost=lambda stack: any(entry['id'] in self.lost for entry in stack), usual=level if level in levels.BUILT_IN else None)
        bench.lands = lambda after: (self._landed(self.levels.values(bench.stack), after) or (after,))[0] if self.bench is bench else after
        return bench

    def _open(self, level):
        """The bench of a level, which keeps what was done there while another one is looked at; None: there is no such level here."""
        if level not in self.benches and (stack := self._stack_of(level)):
            self.benches[level] = self._bench(stack, level)
            self.benches[level].origin = self._took(level), ''
            if self._waited(level):     # what was chosen before the launcher was closed
                self.benches[level].wear(self._waited(level)['stack'], origin=(levels.taken_away(self._waited(level)).get('before'), ''))
        return self.benches.get(level)

    def _each(self, work):
        """Do `work` for every level that was looked at, each with its own bench."""
        shown = self.level, self.bench
        try:
            for self.level, self.bench in list(self.benches.items()):
                work()
        finally:
            self.level, self.bench = shown

    _levels = _found = None

    @property
    def levels(self):
        if self._levels is None:
            rows = level_choices.choices(self.data, usable=lambda identity: resolve.usable(self.data, identity, self.machine))
            self._levels, self._found = levels.Levels(self.sets, self.data, self.machine, rows), None
        return self._levels

    def _stack_of(self, level):
        """The stack a level has, not what is chosen for it now; None when there is none."""
        known = self.levels
        if self._found is None or self._found[0] is not self.kept:
            self._found = self.kept, levels.whole(self.kept), {}
        _, kept, stacks = self._found
        if level not in stacks:
            if level in levels.BUILT_IN:
                stacks[level] = (known.built_in(kept, level) or (None,))[0]
            else:
                stacks[level] = next((row['stack'] for row in kept['sets'] if row['uid'] == level), None)
        return stacks[level]

    def _took(self, level):
        """What the count of steps a level has took away from it (level_choices.move), as it is written down."""
        kept = levels.whole(self.kept)
        return levels.taken_away(kept['levels'].get(level) or next((row for row in kept['sets'] if row['uid'] == level), None)).get('before')

    def _move_in(self):
        """What was in use, or waited to be, before the levels were chosen in Create becomes a level of its own, once."""
        using, wanted = self.kept.get('using'), self.kept.get('wanted')
        if not using and not wanted:
            return
        bench, rows, new = self._bench(None, 'light'), [], []
        there = [(name, bench.ready_made(name)) for name in levels.BUILT_IN if name not in levels.whole(self.kept)['levels']]
        there += [(row['uid'], row['stack']) for row in self.kept['sets']]
        original = bench.ready_made('original')
        for stack in [one['stack'] for one in (using, wanted) if one]:
            same = next((level for level, other in there if other and bench.alike(stack, other)), None)
            if same is None and not any(bench.alike(stack, other) for other in new):
                new.append(stack)
                same = (self.words('Original', '原版') if original and bench.alike(stack, original)
                        else self.words('Mine {n}', '我的 {n}', n=len(self.kept['sets']) + len(new)), stack)
            rows.append(same)
        try:
            made = self.sets.moved_in(using, wanted, rows)
        except OSError:                 # it cannot be written now: when the page is opened the next time
            return
        self.kept = self._read()
        if made:
            self.level = made[0]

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
            self.table = self.queue.table()['models']
        except OSError:
            return {}
        return rows_of(self.data, self.table)

    table = ()              # every row of the queue as it was read last, also those of another model

    def _wants(self, stack):
        """The rows a stack names: those of its pieces, and what every video needs for one with a model that is installed beside."""
        named = list(dict.fromkeys(entry['id'] for entry in stack))
        return named + [SharedFiles.row_id] if any('package' in self.data['pieces'].get(identity, {}) for identity in named) else named

    def _needed(self, stack):
        """The rows of the queue a stack still needs."""
        rows = self._rows() if self.rows is None else self.rows
        return [rows[identity] for identity in self._wants(stack) if identity in rows and rows[identity]['state'] != 'ready']

    def _missing(self, stack):
        rows = self._rows() if self.rows is None else self.rows
        lacks = {identity: max(0, rows[identity]['bytes'] - rows[identity]['have_bytes']) for identity in self._wants(stack)
                 if identity in rows and rows[identity]['state'] != 'ready'}
        # One that was added has no row until it is to be used.
        added = {entry['id']: self.data['pieces'][entry['id']].get('source') for entry in stack
                 if entry['id'] not in rows and entry['id'] in self.data['pieces'] and not accel_link.local(self.data['pieces'][entry['id']])}
        return dict(lacks, **{identity: source['bytes'] + self._tables(source) for identity, source in added.items() if source})

    def _tables(self, source):
        """What the first videos with such a file need beside it: fetched with it (method_tables). It is asked for with every
        stack that is weighed, hundreds of times for one view: the disk is asked once for each file, as long as `rows` stands."""
        from . import method_tables
        folder = getattr((getattr(self.queue, 'providers', None) or {}).get('lora'), 'folder', None)
        if not folder:
            return 0
        if self.rows is None or self.tabled[0] is not self.rows:
            self.tabled = self.rows, {}
        known, sha256 = self.tabled[1], source.get('sha256')
        if sha256 not in known:
            known[sha256] = method_tables.lacking(folder, method_tables.of_file(sha256))
        return known[sha256]

    tabled = None, {}       # (the rows it was asked with, {sha256 of a file: what its tables still lack})

    rows = None         # the queue as this view reads it, once for all of its figures
    lost = frozenset()  # the added pieces that were a file of this computer and whose file is not there now

    def _look_files(self):
        """Look which files of this computer are gone (by their size alone); whether they are others than at the last look."""
        before, pieces = self.lost, self.data['pieces']
        self.lost = frozenset(row['piece']['id'] for row in (self.kept.get('added') or [] if self.links is not None else ())
                              if row['piece']['id'] in pieces and accel_link.local(pieces[row['piece']['id']]) and not self.links.has(row))
        return self.lost != before

    # ---- the page's actions ------------------------------------------------------------------------------------
    def _change(self, work, whole=True):
        """Do `work` on the stack of the level. `whole`: the stack is meant as it is, and no count of steps is worked out anew."""
        was = self.levels.values(self.bench.stack)
        done = work()
        if done:
            self.turned = None
            if not whole:
                self._land(was)
            self._settle()
        return done

    def _land(self, was):
        """With other steps or another acceleration a level ends where levels.moved says, wherever it is changed."""
        if (found := self._landed(was, self.bench.stack)) is not None:
            self.bench.stack, self.bench.origin = found[0], (found[1], '')

    def _landed(self, was, stack):
        """(the stack, the level it was before) of a change from the values `was`; None: as it was put on. The rows of the
        lists say by it what a press on them brings, its time with it."""
        now, row = self.levels.values(stack), None
        turned = bool(now['second']) != bool(was['second'])
        if (now['piece'], now['first']) != (was['piece'], was['first']) or turned:
            row = self.levels._row(now['piece'])
        if row is None:
            return None
        have = dict(was, before=(self.bench.origin or (None,))[0])
        ours = self.levels.values(self.bench.ready_made(self.level)) if self.level in levels.BUILT_IN else None
        try:
            if (now['piece'], now['first']) == (was['piece'], was['first']):     # a step cache goes with one pass only
                after = self.levels.moved(have, dict(second=now['second'], size=now['size']))
            elif now['piece'] == was['piece']:
                after = self.levels.moved(have, dict(first=now['first']))
                if turned and bool(after['second']) != bool(now['second']):      # put on or taken away with the same change
                    after = self.levels.moved(after, dict(second=now['second']))
            elif ours and ours['piece'] == now['piece']:
                after = ours            # back to the one it is made with: all as we made it
            elif now['piece'].startswith(read.USER):
                after = self.levels.moved(have, dict(acceleration=row['id'], first=now['first']))       # the steps its own name says
            else:
                after = self.levels.moved(have, dict(acceleration=row['id']))
                if after['piece'] != now['piece']:              # a maker has one for each count of steps, and this one was chosen
                    after = self.levels.moved(have, dict(acceleration=row['id'], first=next(one['usual'] for one in row['first'] if one['piece'] == now['piece'])))
            return self.levels.stack(stack, after), after.get('before')
        except levels.LevelError:
            return None

    def _settle(self):
        """What was chosen is the level's from now on, unless something has to be downloaded for it or it cannot be used."""
        if self.known and self._state() == 'ready':
            self._put_on()

    def _state(self):
        self.rows = self._rows()
        try:
            view = self.bench.view()
            return self._apply(dict(view, loading=self._loading()))['state']
        finally:
            self.rows = None

    def _put_on(self):
        waited = self._waited()
        try:
            kept = self._keep(self.levels.wear, self.level, self.bench.stack, (self.bench.origin or (None,))[0])[1]
        except levels.LevelError as error:
            logging.warning('[FreeVideo] What was chosen could not be put on a quality level (%s).', error.code)
            self._tell('not_done')
            return False
        if kept:
            self.bench.using = [dict(entry) for entry in self.bench.stack]
            self._give_up(waited)
        return kept

    def act(self, name, *arguments):
        """An action on the stack itself: put, take, tune, adjust, undo, redo."""
        if name not in ('put', 'take', 'tune', 'adjust', 'undo', 'redo'):
            raise ValueError(name)
        if name == 'put' and arguments[0] == 'model' and self.bench is not None:
            other = next((row['family'] for row in self._models() if row['id'] == arguments[1]), None)
            if other and other != self.family:
                walked = dict(undo=(*self.walked['undo'], self.family), redo=())
                if not self.choose_model(other):
                    return False
                self.walked = walked
                return True
        if name == 'undo' and self._just_removed():
            return self.restore()       # the last thing done was deleting a set
        if name == 'undo' and self._taken_back():
            return self._put_back_others()
        if name in ('undo', 'redo') and self._walks_model(name):
            return self._walk_model(name)
        if name in ('tune', 'adjust') and self.bench is not None:
            name, arguments = self._with_second(name, arguments)
        walks = name in ('undo', 'redo')
        was = None if walks or self.bench is None else dict(level=self.level, was=self.bench.stack, written=self.levels.written(levels.whole(self.kept), self.level))
        done = self.bench is not None and self._change(lambda: getattr(self.bench, name)(*arguments), whole=walks)
        if done and was:
            self.walked = dict(self.walked, redo=())
        if done and was and self.bench.stack is not was['was']:
            self.turned = dict(was, stack=self.bench.stack)
        if done and not self.kept.get('hinted'):
            self.hinted()               # whoever changed something needs no hint
        return done

    # ---- the same for the other levels ---------------------------------------------------------------------------
    # The last change of a level: {level, was, written, stack}; once others() was done, also what came of it (`said`) and how it is
    # taken back (`were`, `gave`, `later`, `before`).
    turned = None

    def _slots(self, slot):
        """The places of the group a place is in: one list serves them all, and its first place names it."""
        return next((group['slots'] for group in self.bench.groups() if slot in group['slots']), [slot])

    def _kind(self, was, now):
        """(what a change was, what it asks of another level): another acceleration, other steps, a step cache, or other pieces."""
        old, new = self.levels.values(was), self.levels.values(now)
        before, after = self.levels._row(old['piece']), self.levels._row(new['piece'])
        if old['piece'] != new['piece'] and (before is None or before is not after):
            return 'sampler', dict(acceleration=after['id']) if after else None
        fields = {field: new[field] for field in ('first', 'second', 'size') if old[field] != new[field]}
        if fields:
            return 'steps', dict(first=new['first']) if 'first' in fields else fields
        ours, theirs = self.levels._others(was), self.levels._others(now)
        places = {slot: theirs.get(slot, []) for slot in dict.fromkeys([*ours, *theirs]) if slot != levels.CACHE and ours.get(slot, []) != theirs.get(slot, [])}
        if places:
            return self._slots(next(iter(places)))[0], places
        return (levels.CACHE, dict(cache=new['cache'])) if old['cache'] != new['cache'] else (None, None)

    def _way(self, stack):
        """(the acceleration, whether there is a second pass): counts of steps are only alike between levels that share both."""
        found = self.levels.values(stack)
        return (self.levels._row(found['piece']) or {}).get('id'), bool(found['second'])

    def _alike_for(self, level, kind, asks, way):
        """(the stack of `level` with the same change, what a count took away); None: it has it, or is made in a way the change says
        nothing to. LevelError: it cannot have it."""
        stack = self._stack_of(level)
        have = self.levels.values(stack)
        if kind not in ('sampler', 'steps', levels.CACHE):
            made = self.levels.dressed(stack, have, asks)
            if any(self.levels._others(made).get(slot, []) != pieces for slot, pieces in asks.items()):
                raise levels.LevelError(409, 'not_together')
            return None if self.bench.alike(made, stack) else (made, self._took(level))
        maker = self.levels._row(have['piece'])
        if kind == 'sampler':
            if maker is not None and maker['id'] == asks['acceleration']:
                return None
        elif self._way(stack) != way:
            return None
        ours = self.levels.values(self.bench.ready_made(level))
        if kind == 'sampler' and (self.levels._row(ours['piece']) or {}).get('id') == asks['acceleration']:
            after = ours            # back to the one it is made with: all as we made it
        else:
            after = self.levels.moved(dict(have, before=self._took(level)), asks)
        if any(after[field] != asks[field] for field in ('first', 'second', 'size') if field in asks):
            raise levels.LevelError(409, 'not_together')
        if self.bench.why_not(after['piece']):
            raise levels.LevelError(409, 'not_here')
        made = self.levels.stack(stack, after)
        return None if self.bench.alike(made, stack) else (made, after.get('before'))

    def _became(self, level, was, now):
        """[how a level is made otherwise than before with another acceleration]: at most one, the first that holds."""
        old, new = self.levels.values(was), self.levels.values(now)
        what = 'second_on' if new['second'] and not old['second'] else 'second_off' if old['second'] and not new['second'] else 'size' if old['size'] != new['size'] else None
        return [dict(level=level, what=what, n=new['size'], m=old['size'])] if what else []

    def _for_others(self, level, kind, asks, way):
        """({level: its new stack, as _alike_for}, [levels that cannot have it]) of the five beside `level`. Where both are as we made
        them they are meant to differ: `level` may just have been put back."""
        can, cannot = {}, []
        for other in levels.BUILT_IN:
            if other != level and self._stack_of(other) and not (self._ours(kind, level) and self._ours(kind, other)):
                try:
                    if (made := self._alike_for(other, kind, asks, way)) is not None:
                        can[other] = made
                except levels.LevelError:
                    cannot.append(other)
        return can, cannot

    def _settled(self, level):
        """The bench of a level that has what is chosen there; None: that waits, was not written down, or the level is gone."""
        bench, now = self.benches.get(level), self._stack_of(level)
        return bench if bench is not None and now and not self._waited(level) and bench.alike(now, bench.stack) else None

    def _alone(self):
        """What the page says of the level that was changed last, while others of the five have something else; None: nothing. It
        stays while another level is looked at, which is how one finds out."""
        turned = self.turned
        if turned is None or self.bench is None or (bench := self._settled(turned['level'])) is None or turned['stack'] is not bench.stack:
            return None
        if 'said' in turned:
            found = dict(turned['said'], **self._on_their_way(turned['later']))
            return dict(found, same=[] if found['waits'] else self._same_now(turned['before']))
        if turned.get('looked') is not self.kept:       # worked out once for each state of the file
            turned['looked'], turned['found'] = self.kept, self._look_others(turned)
        return turned['found']

    def _same_now(self, before):
        """The levels of the five that are made wholly alike since a change, and were not `before` ({level: its stack then})."""
        there = [level for level in levels.BUILT_IN if self._stack_of(level)]
        for level in there:
            alike = [other for other in there if self.bench.alike(self._stack_of(level), self._stack_of(other))]
            was = [before.get(other) or self._stack_of(other) for other in alike]
            if len(alike) > 1 and any(not self.bench.alike(was[0], stack) for stack in was):
                return alike
        return []

    def _on_their_way(self, later):
        """What became of the levels that waited for a download."""
        rows, waits, broke, lacks = self._rows() if self.rows is None else self.rows, [], [], {}
        for level, stack in later.items():
            waited = self._waited(level)
            if waited and self._as_given(level, waited['stack']) and not any(row['state'] == 'failed' and row['id'] in waited['rows'] for row in rows.values()):
                waits.append(level)
                lacks.update(self._missing(stack))
            elif waited or not self._stack_of(level) or not self.bench.alike(self._stack_of(level), stack):
                broke.append(level)
        return dict(waits=waits, waits_bytes=sum(lacks.values()) or None, broke=broke)

    def _look_others(self, turned):
        kind, asks = self._kind(turned['was'], turned['stack'])
        if not asks or kind == plugin_pieces.RULE:          # kept for each level: what it is good for depends on its steps
            return None
        can, cannot = self._for_others(turned['level'], kind, asks, self._way(turned['stack']))
        if not can and not cannot and kind not in ('steps', levels.CACHE):
            return None             # all of them have it
        return self._said(turned['level'], kind, turned['stack'], others=list(can), became=self._became(turned['level'], turned['was'], turned['stack']) if kind == 'sampler' else [],
                          same=self._same_now({turned['level']: turned['was']}))

    def _said(self, level, kind, stack, **more):
        slots = [levels.SAMPLER] if kind == 'sampler' else [] if kind == 'steps' else self._slots(kind)
        piece = next((entry['id'] for entry in stack if entry['slot'] in slots), None)
        return dict(dict(level=level, kind=kind, name=self.data['pieces'].get(piece, {}).get('show', {}).get('name'), became=[], others=[], done=False, changed=[],
                         kept_out=[], waits=[], waits_bytes=None, broke=[], same=[]), **more)

    def _asked_of(self, kind, stack):
        """(kind, asks) of all that `stack` has in one list of the page, for the levels that have something else there."""
        have = self.levels.values(stack)
        if kind == levels.CACHE:
            return kind, dict(cache=have['cache'])
        if kind != levels.SAMPLER:
            return kind, {slot: self.levels._others(stack).get(slot, []) for slot in self._slots(kind)}
        maker, _ = self._way(stack)
        if maker is None:
            return kind, None
        if any(self._way(self._stack_of(level))[0] != maker for level in levels.BUILT_IN if self._stack_of(level)):
            return 'sampler', dict(acceleration=maker)
        return 'steps', dict(first=have['first'], **(dict(second=have['second']) if have['second'] else {}))

    def _in_list(self, kind, stack):
        """What a stack has in one list of the page, to be compared."""
        have = self.levels.values(stack)
        return (self._way(stack), have['first'], have['second']) if kind == levels.SAMPLER else have['cache'] if kind == levels.CACHE \
            else [self.levels._others(stack).get(slot, []) for slot in self._slots(kind)]

    def _ours(self, kind, level):
        """Whether one of the five has the acceleration we made it with, or in another list what goes with the one it has."""
        if kind != 'sampler':
            return self._as_made(levels.SAMPLER if kind == 'steps' else kind, level)
        return level in levels.BUILT_IN and self._way(self._stack_of(level))[0] == self._way(self.bench.ready_made(level))[0]

    def _as_made(self, kind, level):
        """Whether one of the five has in this list what we made it with, or for another acceleration what goes with that one."""
        if level not in levels.BUILT_IN:
            return False
        stack, ours = self._stack_of(level), self.bench.ready_made(level)
        if kind == levels.SAMPLER and (maker := self._way(stack)[0]) and maker != self._way(ours)[0]:
            try:
                after = self.levels.moved(self.levels.values(ours), dict(acceleration=maker))
            except levels.LevelError:
                return False
            return self._in_list(kind, stack) == ((maker, bool(after['second'])), after['first'], after['second'])
        return self._in_list(kind, stack) == self._in_list(kind, ours)

    _differs = None

    def differs(self):
        """The lists (by their first place) in which another of the five has something else than the level on the page and can have
        the same. Not where both are as we made them: they are meant to differ."""
        bench = self._settled(self.level)
        if bench is None or not self.known:
            return []
        if self._differs is None or self._differs[0] is not self.kept or self._differs[1] is not bench.stack:
            stack, found = self._stack_of(self.level), []
            for kind in [group['slots'][0] for group in bench.groups()]:
                others = [level for level in levels.BUILT_IN if level != self.level and self._stack_of(level)
                          and self._in_list(kind, self._stack_of(level)) != self._in_list(kind, stack)]
                asked, asks = self._asked_of(kind, stack) if others else (kind, None)
                if asks and {*self._for_others(self.level, asked, asks, self._way(stack))[0]} & {*others}:
                    found.append(kind)
            self._differs = self.kept, bench.stack, found
        return self._differs[2]

    def others(self, kind=None):
        """The last change for the others of the five as well, or all that the level on the page has in the list `kind`: each in its own
        way (level_choices.move). What is here is given to them in one writing, all or none; what has to be downloaded is waited for
        as if it had been chosen there. One undo() takes all of it back, with the change it began with."""
        if self.bench is None or not self.known:
            return False
        if kind is None:
            found, turned = self._alone(), self.turned
            if found is None or found['done']:
                return False
            kind, asks = self._kind(turned['was'], turned['stack'])
        else:
            if kind not in self.differs():
                return False
            turned = dict(level=self.level, was=None, written=None, stack=self.bench.stack)
            kind, asks = self._asked_of(kind, turned['stack'])
            found = self._said(self.level, kind, turned['stack'])
        kept, shown = levels.whole(self.kept), self.level
        can, cannot = self._for_others(turned['level'], kind, asks, self._way(turned['stack']))
        if not can:
            return False
        were = {turned['level']: turned['written']} if turned['was'] is not None else {}
        were.update((level, self.levels.written(kept, level)) for level in can)
        before = dict({level: self._stack_of(level) for level in can}, **({turned['level']: turned['was']} if turned['was'] is not None else {}))
        later = {level: made for level, made in can.items() if self._missing(made[0]) or self._needed(made[0])}
        now = {level: made for level, made in can.items() if level not in later}
        waited = [row for level in now if (row := self._waited(level))]
        try:
            if now and not self._keep(self.levels.give, now)[1]:
                return False
        except levels.LevelError as error:
            logging.warning('[FreeVideo] A change could not be given to the other quality levels (%s).', error.code)
            self._tell('not_done')
            return False
        for row in waited:
            self._give_up(row)
        for level in can:
            self.benches.pop(level, None)       # opened anew when they are looked at
        waits = {}
        try:
            for level, (stack, took) in later.items():
                try:
                    self.level, self.bench = level, self._open(level)
                    self.bench.wear(stack, origin=(took, ''))
                    done = self.use()
                except Exception as error:      # the levels before it have theirs by now: that is said, and can be taken back
                    logging.warning('[FreeVideo] The download for another quality level could not be asked for (%s).', type(error).__name__)
                    done = False
                    self.kept = self._read()
                    if (left := self._waited(level)) and self.bench.alike(left['stack'], stack):
                        self._keep(self.sets.want, level, None)
                if done:
                    waits[level] = stack
                else:                           # no room, or the queue takes nothing: it stays as it was
                    self.benches.pop(level, None)
                    cannot.append(level)
        finally:
            self.level, self.bench = shown, self._open(shown)
        kept, given = levels.whole(self.kept), [level for level in were if level in now or level in waits or level == turned['level']]
        turned.update(later=waits, before={level: before[level] for level in given}, were={level: were[level] for level in given},
                      gave={level: self.levels.written(kept, level) for level in given if level not in waits})
        became = found['became'] + [row for level, (stack, _) in can.items() if kind == 'sampler' and level in given for row in self._became(level, before[level], stack)]
        turned['said'] = dict(found, done=True, others=[], became=became, changed=[level for level in levels.BUILT_IN if level in now],
                              kept_out=[dict(level=level, name=found['name']) for level in levels.BUILT_IN if level in cannot])
        self.turned, self.removed = turned, None
        return True

    def _as_given(self, level, stack):
        """Whether this is what others() chose for a level that has to wait for it."""
        later = (self.turned or {}).get('later', {})
        return level in later and self.bench.alike(stack, later[level])

    def _taken_back(self):
        """Whether the next undo takes back what others() did, whichever level is looked at."""
        return self.turned is not None and 'said' in self.turned and not self._just_removed()

    def _put_back_others(self):
        """All of others() at once, but for a level that was changed again since."""
        turned, kept = self.turned, levels.whole(self.sets.read())
        were = {level: was for level, was in turned['were'].items()
                if (self._as_given(level, waited['stack']) if (waited := kept['waiting'].get(level))      # another page may have chosen since
                    else self.levels.written(kept, level) == turned['gave'][level] if level in turned['gave']
                    else self._stack_of(level) and self._as_given(level, self._stack_of(level)))}
        waited = [row for level in were if (row := self._waited(level))]
        if not self._keep(self.levels.put_back, were)[1]:
            return False
        self.turned = None
        for row in waited:
            self._give_up(row)
        for level in were:
            bench, stack = self.benches.get(level), self._stack_of(level)
            if level == turned['level'] and bench is not None and bench.past and bench.alike(bench.past[-1][0], stack or []):
                bench.undo()                    # it can be done again there
                bench.using = [dict(entry) for entry in stack]
            else:
                self.benches.pop(level, None)
        self.bench = self._open(self.level)
        self.bench._say([])
        return True

    def _meant(self):
        """The piece of each maker that the level is made with when that maker is chosen, and not a count of its steps."""
        have, found = dict(self.levels.values(self.bench.stack), before=(self.bench.origin or (None,))[0]), set()
        ours = self.levels.values(self.bench.ready_made(self.level)) if self.level in levels.BUILT_IN else None
        for row in self.levels.rows:
            if ours and self.levels._row(ours['piece']) is row:
                found.add(ours['piece'])
                continue
            try:
                found.add(self.levels.moved(have, dict(acceleration=row['id']))['piece'])
            except levels.LevelError:
                continue
        return found

    def options(self, slot, planned=False, places=None):
        self.rows = self._rows()
        try:
            if slot == 'model':         # which weights of one are read goes with the acceleration, and is not a choice
                return self._models() if self.bench is not None else []
            found = self.bench.options(slot, planned, places) if self.bench is not None and slot in self.bench.slots else []
            if slot == levels.CACHE:    # what no level is offered with is shown only where it is on
                found = [row for row in found if row['here'] or level_choices.cache_of(row['id']) in self._caches()]
            if not self.known:          # which weights are installed is not known yet: those of another precision would be listed and then go
                found = [row for row in found if row['here'] or 'installed' not in self.data['pieces'][row['id']].get('needs_machine', {})]
            meant = self._meant() if slot == levels.SAMPLER and self.bench is not None else ()
            for row in found:           # its own time here, where such a video was made with it
                if slot == levels.SAMPLER:
                    row['meant'] = row['id'] in meant
                stack, estimate = row.pop('stack'), dict(seconds=row['seconds'], left_out=row['left_out'])
                row.update(sure=row['can'] and self._sure(estimate, stack), first_use=row['can'] and self._first_use(estimate, stack))
            return found
        finally:
            self.rows = None

    def look(self, slot, identity, places=None):
        return self.bench.look(slot, identity, places) if self.bench is not None else None

    @property
    def code_name(self):
        """What the set of a code put on is called there."""
        return (self.bench and self.bench.origin or (None, ''))[1]

    def _first(self):
        """What the count of first-pass steps on the page goes with (level_choices); {} of a piece nothing is known of."""
        have = self.levels.values(self.bench.stack)
        row = self.levels._row(have['piece'])
        return next((one for one in row['first'] if one['steps'] == have['first']), {}) if row else {}

    def _caches(self):
        """The step caches that are offered with the steps on the page."""
        first = self._first()
        return level_choices.caches(first, self.levels.values(self.bench.stack)['second']) if first else ()

    def _with_second(self, name, arguments):
        """A new count of first-pass steps with the second pass that goes with it, where the one there is would be too long."""
        values = {arguments[2]: arguments[3]} if name == 'tune' else arguments[2]
        if set(values) != {'steps'}:
            return name, arguments
        have = self.levels.values(self.bench.stack)
        try:
            after = self.levels.moved(have, dict(first=int(values['steps'])))
        except (levels.LevelError, TypeError, ValueError, OverflowError):
            return name, arguments
        return ('adjust', (*arguments[:2], dict(values, refine_steps=after['second']))) if have['second'] and after['second'] not in (0, have['second']) else (name, arguments)

    def wear(self, level):
        """Look at a level. Nothing is changed by that, and Create keeps the one that is chosen there."""
        if self.taking:
            self.close_code()       # a set of a plugin whose files are still looked at: another level was wanted meanwhile
        bench = self._open(level) if self.bench is not None else None
        if bench is None:
            return False
        if level != self.level:
            bench.said, self.level, self.bench = self.bench.said, level, bench      # what was said is not said once more
            self.close_places()
            try:
                self.sets.remember(level=level)
            except OSError:
                pass                    # only what is opened first the next time
        return True

    def save(self, name=''):
        """Keep the stack on the page as a new level, and look at that one; one from a code keeps the name it came with."""
        made = self._save(self.code_name or name, self.bench.stack, (self.bench.origin or (None,))[0]) if self.bench is not None else None
        if made:
            self.bench.origin = (self.bench.origin or (None,))[0], ''        # that name is used once
            self.wear(made)
        return made

    def _just_removed(self):
        """Whether nothing was changed or saved since a set was deleted."""
        return self.removed is not None and self.bench is not None and self.bench.stack is self.removed_from

    def _save(self, name, stack, before=None, brought=None):
        row, _ = self._keep(self.sets.keep, name, stack, before, brought)
        if row:
            self.removed_from = None
        return row['uid'] if row else None

    def rename(self, uid, name):
        return bool(self._keep(self.sets.rename, uid, name)[0])

    def remove(self, uid):
        waited = self._waited(uid)
        if uid in levels.BUILT_IN or not self._stack_of(uid) or not self._keep(self.levels.remove, uid)[1]:
            return False
        self._give_up(waited)
        self.benches.pop(uid, None)
        if self.level == uid:
            self.wear(self._usual())
        self.removed, self.removed_from = (self._put_back, uid), self.bench.stack
        return True

    def _put_back(self, uid):
        self.levels.restore(uid)
        self.kept = self._read()
        self.wear(uid)

    def restore_level(self, level):
        """One of the five as we made it, without what waited for a download; undo() brings back what it was."""
        ours = self.bench.ready_made(level) if self.bench is not None and level in levels.BUILT_IN else None
        if not ours or not self.wear(level):
            return False
        waited = self._waited()
        if not self._keep(self.levels.remove, level)[1]:
            return False
        self._give_up(waited)
        self.turned = None
        self.bench.wear(ours, origin=(None, ''))
        self.bench.using = [dict(entry) for entry in ours]
        return True

    def restore_all(self):
        """All of the five as we made them, without what waited for a download; one restore() brings all of them back. False
        where none of them had a change or waited."""
        if self.bench is None:
            return False
        waiting = {level: row for level in levels.BUILT_IN if (row := self._waited(level))}
        changed, kept = self._keep(self.levels.restore_five)
        if not kept or not changed and not waiting:
            return False
        self.turned = None
        for row in waiting.values():
            self._give_up(row)
        for level in levels.BUILT_IN:
            if level != self.level:         # the others are opened anew when they are looked at
                self.benches.pop(level, None)
        ours = self.bench.ready_made(self.level) if self.level in changed or self.level in waiting else None
        if ours:
            self.bench.wear(ours, origin=(None, ''))
            self.bench.using = [dict(entry) for entry in ours]
        if changed:
            self.removed, self.removed_from = (self._put_back_all, changed), self.bench.stack
        return True

    def _put_back_all(self, changed):
        for level in changed:
            self.levels.restore(level)
        self.kept = self._read()
        for level in changed:
            if level != self.level:
                self.benches.pop(level, None)
        if self.level in changed:
            stack = self._stack_of(self.level)
            if stack:
                self.bench.wear(stack, origin=(None, ''))
                self.bench.using = [dict(entry) for entry in stack]

    def again(self, level):
        """A level that was turned off after failures is tried again."""
        if self._stack_of(level) is None:
            return False
        return self._keep(self.levels.again, level)[1]

    def restore(self):
        if self.removed is None:
            return False
        kept = self._keep(*self.removed)[1]
        if kept:
            if self.removed[0] == self.sets.add:
                self._take_in(self.removed[1]['piece'])
            self.removed = self.removed_from = None
        return kept

    def _asked(self):
        """(what the time is worked out for, the sizes there are to choose from): of another model those it has, where a larger one
        that was chosen is its largest."""
        ask = self.kept['ask']
        if self.family == read.OWN:
            return ask, list(accel_sets.PIXELS)
        sizes = video_models.sizes_of(video_models.row(self.family), accel_sets.PIXELS, self.bench.plan(self.bench.timed())['sampler'].get('steps'))
        return dict(ask, pixels=ask['pixels'] if ask['pixels'] in sizes else max(sizes)), sizes

    def ask(self, seconds, ratio, pixels):
        if self.bench is not None and pixels == self._asked()[0]['pixels']:
            pixels = self.kept['ask']['pixels']         # only the length was changed: the size that was chosen is there again where the steps have it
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
        except Exception as error:      # noqa: BLE001 - whatever a site answers, the page goes on
            _where(error, 'A link or a file could not be looked at')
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
        kept = dict(accel_link.written(made, self.found, self.link['chosen']), public=self.found['public'])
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
        except Exception as error:      # noqa: BLE001
            _where(error, 'A file of this computer could not be added')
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
        """Whether this computer can use the model an added LoRA goes with. There is none that goes with another video model."""
        if self.family != read.OWN:
            return False
        model = accel_link.base(self.data)
        return model is None or resolve.usable(self.data, model['id'], self.bench.machine) is None

    def _put_added(self, identity):
        """Put it on, with the model it goes with where the stack has another one."""
        model = accel_link.base(self.data)
        with_model = [('model', model['id'])] if model is not None and not self.bench._here(model['id']) else []
        return self._change(lambda: self.bench.put_all([*with_model, (accel_link.SLOT, identity)]), whole=False)

    def _not_awaited(self, name):
        """The file of this download is here from elsewhere: a stack that waited for it waits for the others only."""
        for level, waited in (self.kept.get('waiting') or {}).items():
            if name not in waited['rows']:
                continue
            from .model_store import ModelError
            try:
                row = next((row for row in self.queue.table()['models'] if row['id'] == name), None)
                if row and name in waited['ours'] and 'cancel' in row['can']:
                    self.queue.act(name, 'cancel')
            except (ModelError, OSError):
                pass                    # it goes on, and finds the file there at its end
            self._keep(self.sets.want, level, waited['stack'], *([one for one in waited[rows] if one != name] for rows in ('rows', 'ours')), waited.get('before'))

    def _not_added(self, identity, stack):
        """restore() right after add_link(): the stack as it was, and the piece off the list again. Nothing once anything else was done."""
        if self.bench.stack is stack:
            self._change(self.bench.undo)
        elif not self._in_use(identity):
            return
        if self._in_use(identity) or self.bench._here(identity):
            self._tell('added_in_use')
        else:
            self.sets.drop(identity)
            self._leave(identity)

    def _in_use(self, identity):
        """Whether a level has this piece, waits for it, or has it on its page."""
        return self._holds(identity, *(self._stack_of(level) for level in self._all()), *(row['stack'] for row in (self.kept.get('waiting') or {}).values()),
                           *(bench.stack for bench in self.benches.values() if bench is not self.bench))

    def _all(self):
        return [*levels.BUILT_IN, *(row['uid'] for row in self.kept['sets'])]

    @staticmethod
    def _holds(identity, *stacks):
        return any(entry['id'] == identity for stack in stacks for entry in stack or [])

    def _leave(self, identity):
        del self.data['pieces'][identity]
        self._look_files()
        for bench in self.benches.values():
            bench.past = [step for step in bench.past if not self._holds(identity, step[0])]
            bench.later = []
        self._forget()

    def _forget(self):
        """The pieces are others now."""
        self._levels = None
        for bench in self.benches.values():
            bench.forget()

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
        self._forget()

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
            ours = [entry['id'] for name in (self.bench.usual or SETS[0], SETS[0]) for entry in self.bench.ready_made(name) if entry['slot'] == accel_link.SLOT]
            if not any(self._change(lambda other=other: self.bench.put(accel_link.SLOT, other), whole=False) for other in dict.fromkeys([*ours, *usual])
                       if other != identity):       # whichever weights it is made for: an added one may have brought others along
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
        stack = self._stack_of(uid) if uid else self.bench.stack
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
            self._to_code(text)
            found = accel_code.scan(self.data, text)
        except accel_code.Bad:
            return False
        return self._show_code(found)

    code_from = None        # the model whose page this was before a code of another one was looked at

    def _to_code(self, text):
        """Look at the page of the video model a code is for, if that is another one of the list. Videos go on being made with the one in use."""
        if self.bench is None or not accel_code.scan(self.data, text)['newer']:
            return
        for row in self._models():
            if row['family'] != self.family and not accel_code.scan(self._of(row['family'])[0], text)['newer']:
                before = self.family
                self.turn(row['family'])
                self.code_from = before
                return

    def _code_used(self):
        """What was looked at is put on: videos are made with its model from now on, or once that is downloaded and asked for (use)."""
        before, self.code_from = self.code_from, None
        if before:
            self.walked = dict(undo=(*self.walked['undo'], before), redo=())
            self.choose_model(self.family)
        return True

    def _show_code(self, found):
        """What a code said, on the page. A piece of it that is in a repository is looked at there just as a pasted link is:
        what a code says of it is only where it is."""
        self._close_code()
        if not found['stack'] or self.bench is None:
            return False
        beside, found['beside'] = found['beside'], []
        brought = found.pop('brought', [])
        self.shown = dict(found, asked=None, taken={}, was={}, base=found['stack'], left=[dict(slot=slot) for slot in found['left']])
        self.shown['brought'] = [row for row in brought if resolve.usable(self.data, row['id'], self.machine) is not None]
        for row in brought:
            if row not in self.shown['brought']:
                self._came(row, row['id'])
            else:
                self.shown['left'].append(dict(slot=row['slot'], name=row['name'], why='plugin', plugin=dict(id=row['plugin'], name=row['title'], off=resolve.usable(self.data, row['id'], self.machine) == 'plugin_off')))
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
                self.shown['taken'][made['id']] = dict(accel_link.written(made, found, row['file']), public=True)
            if not self._came(asked, made['id']) and new:
                self._let_go()          # settings that are not this piece's: said as one that is not in the code
        if reason is not None:
            self.shown['left'].append(dict(slot=asked['slot'], name=asked['name'], why=reason, steps=steps))
        self.wishes = None
        self._fill()
        return self._make_set() if self.taking else True

    def _came(self, row, identity):
        entries = accel_code.entries_of(self.data, row, identity)
        if entries is None:
            self.shown['left'].append(dict(slot=row['slot']))
            return False
        self.shown['base'] = self.shown['base'] + entries
        return True

    def _fill(self):
        """The code's stack, whole: where it says nothing of a place, what stands there on the page goes on, or what the model
        comes with where that one does not go with the rest: the first of its list that can be used here. The piece of its original
        set comes after those, as that set has no acceleration."""
        stack, asked = self.shown['base'], self.shown['asked']
        for slot in [row['slot'] for row in self.shown['left'] + ([asked] if asked else [])]:
            spec = resolve.spec_of(self.data, stack)
            usual = next((one['fallback'] for one in spec['slots'] if one['id'] == slot), None)
            if usual is None or any(entry['slot'] == slot for entry in stack):
                continue
            own = [*usual, *(i for i in spec['original'] if slot in self.data['pieces'][i]['slots'])]
            mine = [entry for entry in self.bench.stack if entry['slot'] == slot]
            if slot == accel_link.SLOT and mine and all(resolve.fit(self.data, stack, entry, self.bench.machine)['notes'] for entry in mine):
                stack = self._with_mine(stack)      # an acceleration that has weights of its own: they stay with it, as the page says
                continue
            for entry in mine + [dict(slot=slot, id=i, by='person') for i in own]:
                got = resolve.fit(self.data, stack, entry, self.bench.machine)
                if not got['notes']:
                    stack = got['stack']
                    break
        self.shown['stack'] = stack

    def _with_mine(self, stack):
        """The acceleration of the page with the weights it stands on, and of a code's stack what goes with them."""
        kept = ('model', 'precision', accel_link.SLOT)
        out = [entry for entry in self.bench.stack if entry['slot'] in kept]
        for entry in stack:
            if entry['slot'] not in kept:
                got = resolve.fit(self.data, out, entry, self.bench.machine)
                out = out if got['notes'] else got['stack']
        return out

    def _let_go(self):
        """Pieces that were only there to show a code."""
        for identity in self.shown['taken'] if self.shown is not None else ():
            self.data['pieces'].pop(identity, None)
            if self.shown['was'].get(identity):
                self.data['pieces'][identity] = self.shown['was'][identity]     # on the list before, its file gone
        if self.shown is not None and self.shown['taken']:
            self.shown['taken'] = {}
            self._look_files()
            self._forget()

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
        elif self.wished != self.bench.stack:       # the level changed meanwhile, so the rows of its own pieces are others: only the code's keep their ticks
            kept = {row['index'] for row in can if not row['gone']}
            self.wishes = [wish for wish in self.wishes if wish[0] in kept] + [(row['index'], True) for row in can if row['gone']]
        self.wished = copy.deepcopy(self.bench.stack)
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
            self._to_code(text)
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
            self._change(lambda: self.bench.wear(made, origin=(None, '')))
            self.bench.said['items'] = [dict(code='some_worn', n=len(chosen))] + said
            return self._code_used()
        self._change(lambda: self.bench.wear(self.shown['stack'], origin=(None, self.shown['name'])))
        self.bench.said['items'] = [dict(code='code_worn', name=self.shown['name'])]
        if self.shown['newer']:             # said under the code too, but the key may be pressed before that is read
            self.bench.said['items'].append(dict(code='left_newer', n=self.shown['newer']))
        return self._code_used()

    def save_code(self, name=None):
        if self.shown is None or self.shown['asked'] or not self._keep_taken(self.shown['stack']):
            return None
        return self._save(self.shown['name'] if name is None else name, self.shown['stack'])

    # ---- a set of a plugin ---------------------------------------------------------------------------------------
    taking = None           # (its name, which one it is) while a piece of it is looked at where it is offered; then its code is not shown

    @staticmethod
    def _mark(row):
        """Which set of which plugin: another code is another set."""
        return [row['plugin'], hashlib.sha256(row['code'].encode()).hexdigest()[:16]]

    def _made_of(self, row):
        """The level that was made of a plugin's set and is still there, for the model of this page."""
        return next((one['uid'] for one in self.kept['sets'] if one.get('brought') == self._mark(row)), None)

    def wear_set(self, plugin, code, name=''):
        """A set of a plugin as a level of one's own with its name, and that one looked at. Where it was made into one before, that is
        looked at, as it is now. What it needs is downloaded as for any level. `name`: the one of its names that is shown."""
        row = next((row for row in self._brought() if (row['plugin'], row['code']) == (plugin, code)), None) if self.bench is not None else None
        if row is None:
            self._tell('not_done')
            return False
        self.close_code()
        try:
            self._to_code(code)
            had = self._made_of(row)
            if had:
                return self.wear(had) and self._code_used()
            shown = self._show_code(accel_code.scan(self.data, code))
        except accel_code.Bad:
            shown = False
        if not shown:
            self.close_code()
            self._tell('not_done')
            return False
        self.taking = name if name in row['label'].values() else row['label'].get('en', ''), self._mark(row)
        return True if self.shown['asked'] else self._make_set()

    def _make_set(self):
        (name, mark), stack = self.taking, self.shown['stack']
        whole = not self.shown['left'] and self._keep_taken(stack)      # a piece that could not be had: it would be another set
        made = self._save(name, stack, None, mark) if whole else None
        if not made:
            self.close_code()
            if not whole:
                self._tell('not_done')
            return False
        self._close_code()
        self.wear(made)
        return self._code_used()

    def take_from_code(self, index):
        """Only one piece of the code's stack, put on as if chosen on the page."""
        rows = self._shown_rows()
        if self.bench is None or not 0 <= index < len(rows):
            return False
        row = rows[index]
        if not self._keep_taken([row]):
            return False
        return self._change(lambda: self.bench.put(row['slots'][0], row['id'], row['slots'], row['settings'])) and self._code_used()

    def close_code(self):
        self._close_code()
        if self.code_from:              # nothing of it was put on
            before, self.code_from = self.code_from, None
            self.turn(before)

    def _close_code(self):
        self._let_go()
        self.shown = self.wishes = self.taking = None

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
            self._keep(self.sets.want, self.level, None)        # it waited for what came and went away with its disk: asked for anew
        return self.use()

    def _movable(self):
        """The rows the page's stack lacks that can be saved elsewhere; none while one of them is being fetched."""
        rows = [row for row in self._needed(self.bench.stack) if row['kind'] == Beside.kind] if self.places is not None else []
        return [] if any(row['state'] in ('downloading', 'checking') for row in rows) else rows       # one that is queued may wait for one that failed

    @staticmethod
    def _to_write(row, goes_on):
        """What is still written of a row; `goes_on`: of a download that was begun and stopped."""
        return (max(0, Page._counted(row) - row['done']) if goes_on else max(0, row['bytes'] - row['have_bytes'])) + row.get('made', 0)

    @staticmethod
    def _counted(row):
        """What the download of a row is counted in: as the one that fetches it says, and while it waits for its turn what it lacks.
        Not its whole size: of a package whose files are here nothing comes, and the count would end far below its end."""
        return row['total'] or max(0, row['bytes'] - row['have_bytes'])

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
        """Give the level what is on its page, once everything that needs is here."""
        view = self.view().get('apply')
        if view is None or not self.known and self.checking() == 'reading' or view['state'] not in ('ready', 'download', 'paused', 'failed'):
            return False
        if view['short']:
            return False                # worked out again just now: the disk has no room, and nothing is begun
        if self.family != video_model.current(self.folder) and not self._model_is(self.family):
            return False
        stack = self.bench.stack
        if view['state'] == 'ready':
            return self._put_on()       # it could not be written down when it was chosen
        from .model_store import LIVE, ModelError
        lacks = self._missing(stack)
        if not self._begin(lacks):
            return False
        rows = self._rows()
        rows = [rows[identity] for identity in lacks]
        # One that is on its way already was asked for elsewhere, or here for the stack before: only the second is this page's to stop.
        waited = self._waited()
        ours = [row['id'] for row in rows if row['state'] not in LIVE]
        earlier = [row['id'] for row in rows if row['state'] in LIVE and waited and row['id'] in waited['ours']]
        rows_can = {row['id']: row['can'] for row in rows}
        try:
            self.queue.forget_dropped(ours)         # before it is written down what the level waits for: the computer may stop between the two
        except OSError:
            pass                    # the queue takes nothing: said where it is asked for the download
        if not self._keep(self.sets.want, self.level, stack, [row['id'] for row in rows], ours + earlier, (self.bench.origin or (None,))[0])[1]:
            return False
        self._give_up(waited, [row['id'] for row in rows])
        try:
            for identity in ours:
                self.queue.act(identity, 'install' if 'install' in rows_can[identity] else 'resume')
            if self.wake is not None:
                self.wake()
        except (ModelError, OSError) as error:
            self._tell('not_started', why=getattr(error, 'reason', None))
            self._keep(self.sets.want, self.level, None)
            return False
        return True

    def _waited(self, level=None):
        """What the level waits for, by default the one on the page: {stack, rows, ours} (accel_sets.want), or None."""
        return (self.kept.get('waiting') or {}).get(level or self.level)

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
        """Another stack was chosen while this one waited for its files: what this page asked for and no level needs now is not
        fetched any further. What is there already stays."""
        from .model_store import ModelError
        needed = {*needed, *(name for row in (self.kept.get('waiting') or {}).values() for name in row['rows'])}
        for row in self._rows().values() if waited else ():
            if row['id'] in waited['ours'] and row['id'] not in needed and 'cancel' in row['can']:
                try:
                    self.queue.act(row['id'], 'cancel')
                except (ModelError, OSError):
                    pass                # it came to its end just now, or goes on and stays unused

    def take_back(self):
        """What was just given to the level is taken back: a video is being made, and none has used it."""
        return self.act('undo')

    def pause(self):
        """Stop the download for now: what is here stays, and use() goes on with it."""
        wanted, done = self._waited(), False
        for row in self._rows().values() if wanted else ():
            if row['id'] in wanted['ours'] and 'pause' in row['can']:
                self.queue.act(row['id'], 'pause')
                done = True
        return done

    def stop(self):
        """Give up the download for a stack; what is there already stays, and the level as it is."""
        waited = self._waited()
        if not waited or not self._keep(self.sets.want, self.level, None)[1]:
            return False
        self._give_up(waited)
        return True

    def poll(self):
        """Whether anything changed: a level has what it waited for once the last file is here."""
        if self.bench is not None and (chosen := video_model.current(self.folder)) != self.model_seen:
            self.model_seen, seen = chosen, self.model_seen
            if seen is not None and chosen != self.family:
                self.turn(chosen)
                return True
        found = self.bench is not None and any([self._look_files(), self._look_plugins()])      # a file of this computer went away or came back, or a plugin
        given_up = self._followed() or found or self.bench is not None and self.checking() != self.said_checking \
            or self.bench is not None and (self.said_away or self.places is not None and self.places.any()) and self._away() != self.said_away     # a disk came or went
        waiting = self.kept.get('waiting')
        if not waiting or self.bench is None:
            return given_up
        rows = self._rows()
        for level, waited in waiting.items():
            if here(waited, rows.values()):
                try:
                    self.levels.arrived(level, waited)
                except OSError:
                    if self.unkept != waited:       # tried again at every look, said once
                        self.unkept = waited
                        self._tell('not_saved')
                    continue
                self.unkept = None
                self._followed()
                continue
            gone = self._gone(level, waited, rows)
            if any(map(self.queue.dropped, gone)):
                self._keep(self.sets.want, level, None)
                continue
            if gone:
                self._ask_again(gone)
            if self.keep_running is not None:
                self.keep_running(list(rows.values()))      # the computer or the downloader stopped while a level waited for its files
        return True

    def _gone(self, level, wanted, rows):
        """The downloads this stack waits for that nobody fetches. Only once it stood so for a moment, as what is to be used is
        written down just before its download is asked for."""
        gone = [row['id'] for row in rows.values() if row['id'] in wanted['rows'] and row['state'] == 'absent' and not row.get('away')]     # one whose disk went away comes back with it
        if not gone:
            self.cancelled.pop(level, None)
            return []
        if self.cancelled.get(level, (None,))[0] != wanted:
            self.cancelled[level] = wanted, self.clock()
        return gone if self.clock() - self.cancelled[level][1] >= GIVEN_UP else []

    def _ask_again(self, gone):
        """What was chosen is still wanted: only a person gives it up. So what went away, or was never asked for because the
        computer stopped just then, is fetched."""
        from .model_store import ModelError
        try:
            self.queue.ask_again(gone)
            if self.wake is not None:
                self.wake()
        except (ModelError, OSError) as error:      # the next look asks again
            logging.warning('[FreeVideo] What a quality level waits for could not be asked for again (%s).', type(error).__name__)

    def _followed(self):
        """Whether a level was changed beside this page: by another one, by what it waited for, or one that failed twice was given up."""
        stamp, before = self.sets.stamp(), self.stamp
        self.stamp = stamp
        if stamp == before and not self.problem or self.bench is None:
            return False
        old, self.kept = self.kept, self._read()
        if self.kept.get('using') or self.kept.get('wanted'):
            self._start()               # an earlier version was used since, or the file could not be read when the page was opened
        changed = self._added_since() or self.kept != old
        for level, bench in list(self.benches.items()):
            now = self._stack_of(level)
            if not now:
                del self.benches[level]                 # it was deleted elsewhere
            elif not bench.alike(now, bench.using):
                if bench.alike(bench.stack, bench.using):
                    bench.stack, bench.origin = [dict(entry) for entry in now], (self._took(level), '')     # nothing was being chosen here
                bench.using = [dict(entry) for entry in now]
        if self.level not in self.benches:
            self.level = self._usual()
            self.bench = self._open(self.level)
        gone = set(self.kept.get('given_up') or ()) - set(old.get('given_up') or ())
        lost = [row for row in self.levels.listing(levels.whole(self.kept))['levels'] if row['at'] in gone] if gone else []
        if lost:
            self._tell('set_dropped', level=lost[0]['id'], name=lost[0]['name'])
        return changed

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
        if self.family != read.OWN:        # what is offered of another model can be made, and says its time once it was
            return estimate['seconds'] is None and self.heard and self.seconds is not None
        return estimate['seconds'] is None and not estimate['left_out'] and not self.bench.lost(stack) and self.heard and self.seconds is not None \
            and self.bench.resolved(stack)['state'] != 'cannot_run' and self.seconds.fits(self.bench.plan(stack), self.kept['ask'])

    def _parts(self):
        """{first, second}: the steps each part takes where the asked length is made in parts and those are not made with the set's
        own steps; else None. No level is named: a person may have changed what that one is."""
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
        return dict(first=sampler['steps'], second=sampler['refine_steps'])

    # ---- what the page shows -----------------------------------------------------------------------------------
    def _brought(self):
        """The sets that plugins bring (plugin_accelerations), each looked at with read_code(); [] where no plugin has one."""
        from . import plugin_accelerations, plugin_host
        try:
            with plugin_host.of(self.folder):
                if not plugin_accelerations.installed():
                    return []
                return plugin_accelerations.offered(self.machine, {row['family'] for row in self._models()})
        except Exception:       # noqa: BLE001 - whatever is wrong with a plugin's folder, the page is shown
            logging.exception('[FreeVideo] The sets of the plugins could not be read')
            return []

    def view(self):
        if self.bench is None:
            return dict(ready=False, failure=self.failure)
        self.rows = self.queued = self._rows()
        try:
            view = self.bench.view()
            sets = [dict(id=name, own=False, can=bool(stack), **(dict(why=None, lacks=None) if stack else self.bench._why_not(name)))
                    for name in levels.offered(self.data, self.family) for stack in [self._stack_of(name)]]
            sets += [dict(id=row['uid'], name=row['name'], own=True, can=True, why=None) for row in self.kept['sets']]
            given_up = self.kept.get('given_up') if isinstance(self.kept.get('given_up'), list) else []
            for row in sets:
                stack = self._stack_of(row['id'])
                row.update(stopped=bool(stack and given_up) and levels.named(row['id'], stack) in given_up, current=row['id'] == self.level, estimate=self.bench.estimate(stack) if stack else None,
                           changed=bool(stack) and not row['own'] and (any(entry['id'].startswith(read.PLUGIN) for entry in stack)        # also while it is off
                                                                                   or not self.bench.alike(stack, self.bench.ready_made(row['id']))))
            shown = None
            if self.shown is not None and not self.taking:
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
            self._sized(view['layers'])
            asked, sizes = self._asked()
            self.drawn = view['layers']
            self.said_checking = self.checking()
            view.update(ready=True, known=self.known, checking=self.said_checking, failure=self.failure if not self.known else None, sets=sets, ask=asked, asks=sizes, loading=self._loading(), code=shown,
                        can_restore=self.removed is not None, problem=self.problem)
            first, maker = self._first(), self.levels._row(self.levels.values(self.bench.stack)['piece'])
            view['alone'] = self._alone()
            brought = self._brought()
            if brought:
                view['brought'] = [dict(row, **({'level': made} if made else {})) for row in brought for made in [self._made_of(row)]]
            if self.taking:
                view['taking'] = self.taking[0]
            view['family'] = self.family
            view['level'], view['second'] = self.level, [one['steps'] for one in maker['first'] if len(one['second']) > 1] if maker else []
            view['seconds'] = first.get('second', [])
            # For a maker that makes no second pass: its line of sizes stands there all the same, grey.
            view['sizes'] = Seconds.first_sizes(self.kept['ask'], sorted({size for piece in self.bench.data['pieces'].values() if 'sampler' in piece['slots']
                                                                          for size in ((piece.get('params') or {}).get('upscale') or {}).get('choices', ())}, reverse=True))
            if first and self._caches() == [level_choices.NONE] and not any(entry['slot'] == levels.CACHE for entry in self.bench.stack):
                view['groups'] = [row for row in view['groups'] if row['slots'] != [levels.CACHE]]      # none goes with these steps
            view['lost'] = sorted(self.lost)
            samplers = self._samplers()
            if samplers:
                view['samplers'] = samplers
                for one in (view, *filter(None, [shown])):
                    one['layers'] = [row for row in one['layers'] if row['slots'] != [plugin_pieces.RULE]]
            plugins = {identity: dict(plugin=said['plugin'], name=said['title']['name'], i18n=said['title']['i18n'], **({'gone': said['gone']} if 'gone' in said else {}))
                       for identity, said in ((identity, piece.get('brought')) for identity, piece in self.data['pieces'].items()) if said}
            if plugins:             # whose those pieces are that a plugin brings, and that it is off or was removed
                view['plugins'] = plugins
            view['makers'] = [row for spec in self.data['specs'].values() for row in spec.get('makers', ())] + component_licenses.makers(
                row for row in self.offered if self._shows(row['id']))
            view['apply'] = self._apply(view)
            view['can_undo'] = view['can_undo'] or self._just_removed() or self._taken_back() or self._walks_model('undo')
            view['can_redo'] = view['can_redo'] or self._walks_model('redo')
            view['differs'] = self.differs()
            view['goes'] = self._goes()
            view['hint'] = not self.kept.get('hinted')
            view['unread_levels'] = bool(self.kept.get('damaged') or self.kept.get('set_aside'))
            view['where'] = self._where()
            view['links'], view['link'] = self.links is not None and self._links_work(), self._link()
            view['added'] = [identity for identity in self.data['pieces'] if identity.startswith(read.USER)]
            view['parts'], view['models'] = self._parts(), len(self.bench.models)
            view['measured'] = bool(self.seconds and self.seconds.records)     # whether any video of this computer is known at all
            view['first_use'] = self._first_use(view['estimate'], self.bench.timed())
            view['sure'] = self._sure(view['estimate'], self.bench.timed())
            return view
        finally:
            self.rows = None

    def _samplers(self):
        """{value, choices: [{id, name}]}: the ways of taking the steps that plugins bring, for the line beside them; None while there is
        none. Listed are those that go with the steps of the page's stack. The one it has stays in the list whatever became of it."""
        rule, stack, pieces = plugin_pieces.RULE, self.bench.stack, self.data['pieces']
        chosen = next((entry['id'] for entry in stack if entry['slot'] == rule), None)
        way = next((entry['id'] for entry in stack if entry['slot'] == levels.SAMPLER), None)
        steps, model = self.levels.values(stack)['first'], resolve.spec_of(self.data, stack)['id']
        barred = any(one['slot'] == rule for one in pieces.get(way, {}).get('excludes', ()))
        fits = [identity for identity, piece in pieces.items() if piece['slots'] == [rule] and model in piece['fits']['model'] and not barred
                and resolve.usable(self.data, identity, self.machine) is None and all(steps >= one.get('steps_below', 0) for one in piece.get('idle', ()))]
        rows = [*([chosen] if chosen and chosen not in fits else []), *fits]
        return dict(value=chosen, choices=[dict(id=identity, name=pieces.get(identity, {}).get('show', {}).get('name') or identity.rpartition('/')[2]) for identity in rows]) if rows else None

    drawn = ()              # the layers as they were said last
    queued = None           # the queue as it was read for them

    def _sized(self, layers):
        for param in (param for row in layers for param in row['params']):
            if param['name'] == 'upscale' and param.get('choices'):
                param['sizes'] = Seconds.first_sizes(self.kept['ask'], param['choices'])

    def names(self):
        """What the pyramid says after a change, and nothing that has to be worked out or looked for on a disk: the rest of
        view() may take its time. What is not known yet stays as it was said last."""
        if self.bench is None:
            return None
        before = {row['id']: row for row in self.drawn}
        # What was not on the pyramid may be one that is still to be downloaded: said as if it were here, its row would call it in use.
        self.rows = self.queued or {}
        try:
            lacks = self._missing(self.bench.stack)
        finally:
            self.rows = None
        layers = self.bench.layers(load=dict(lacks, **{identity: row['bytes'] for identity, row in before.items()}))
        for row in layers:
            row['idle'] = before.get(row['id'], {}).get('idle', False)
        self._sized(layers)
        samplers = self._samplers()
        return dict(layers=[row for row in layers if row['slots'] != [plugin_pieces.RULE]], level=self.level, goes=self._goes(),
                    **({'samplers': samplers} if samplers else {}))

    def _goes(self):
        """What the pyramid will say after the next undo, redo, restoring, and on each level: as `goes` of a row of the lists."""
        bench = self.bench
        ours = bench.ready_made(self.level) if self.level in levels.BUILT_IN else None
        back = [] if self._just_removed() else self.turned['before'].get(self.level, bench.stack) if self._taken_back() else bench.past[-1][0] if bench.past else []
        def other(name):
            _, its, stack = self._of(self.walked[name][-1])
            return its.goes(stack)
        return dict(undo=other('undo') if not self._just_removed() and not self._taken_back() and self._walks_model('undo') else bench.goes(back) if back else [],
                    redo=other('redo') if self._walks_model('redo') else bench.goes(bench.later[-1][0]) if bench.later else [], restore=bench.goes(ours) if ours else [],
                    levels={identity: bench.goes(stack) for identity in [*levels.BUILT_IN, *(row['uid'] for row in self.kept['sets'])]
                            for stack in [self._looked_at(identity)] if stack})

    def _looked_at(self, level):
        """The stack _open() shows of a level: what was chosen there, also where that still waits for its files."""
        return self.benches[level].stack if level in self.benches else (self._waited(level) or {}).get('stack') or self._stack_of(level)

    def _shows(self, identity):
        """Whether the list has a piece at all: it can be had on this computer, or it is on."""
        piece = self.data['pieces'].get(identity, {})
        return any(entry['id'] == identity for entry in self.bench.stack) or bool(piece) and not piece.get('installed_not_offered') \
            and self.bench.why_not(identity) not in NEVER

    def _idle(self, identity):
        """Whether a piece that serves only some lengths does nothing for the video asked for."""
        package = self.data['pieces'].get(identity, {}).get('package')
        if package is None:
            return False
        from .chosen_model import idle
        seconds = self.kept['ask']['seconds']           # a long video is made in parts, whose lengths are not known here
        return idle(package, seconds if seconds < LONG else None, self.bench.resolved(self.bench.stack)['sampler'].get('two_pass'))

    def _apply(self, view):
        wanted, lost = self._waited(), self.bench.lost(self.bench.stack)
        # Of what the level has, or one whose download goes on, what can be downloaded comes first, then the file only the person can
        # bring. Any other stack waits for that file: given to the level without it, it would end what it has for nothing.
        first = not lost or view['same'] or bool(wanted and view['loading'] and self.bench.alike(wanted['stack'], self.bench.stack))
        # One whose bytes are all here may still not be where it belongs.
        state = 'cannot' if view['cannot'] else 'download' if first and (view['bytes'] or self._needed(self.bench.stack)) else 'lost' if lost else 'same' if view['same'] and not wanted else 'ready'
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
            short = max(state == 'failed' and view['loading'].get('short') or 0, self._lacking(rows, goes_on, all_of_it) or 0) or None      # with what comes after the one that failed
            # Another place helps where all that cannot go there has its room.
            movable = self._movable()
            stays = all_of_it - sum(self._to_write(row, goes_on) for row in movable)
            elsewhere = bool(movable and (short or goes_on and view['loading']['reason'] == 'disk_space') and not (stays > 0 and self._lacks(stays)))
        rest = next((row for row in self._needed(self.bench.stack) if row['id'] == SharedFiles.row_id), None) if state == 'download' else None
        return dict(state=state, **self._why(state, view.pop('hitches'), view.pop('cannot')), bytes=wanted, shared=max(0, rest['bytes'] - rest['have_bytes']) if rest else 0, waits=view.pop('waits'), instead=bool(lost and view['same'] and self.bench.usual), same=view.pop('same') and (lost or self.level not in levels.BUILT_IN or not self.bench.alike(self.bench.using, self.bench.ready_made(self.level))), short=short, elsewhere=elsewhere,
                    away=self.said_away['path' if self.said_away['missing'] else 'name'] if state == 'away' else None,
                    missing=state == 'away' and self.said_away['missing'])

    def _why(self, state, hitches, reason):
        """{reason, piece, other, other_id, kind, all, next} of what the page's key says: what is in the way and of which piece, and what helps.
        `next`: 'mend', 'restore' and 'retry' are keys of this page (mend, check), 'plugin' turns the plugin on that brings the piece;
        None: the state has a key of its own."""
        said = dict(reason=reason, piece=None, other=None, other_id=None, kind=None, all=[dict(id=row['id'], why=row['why']) for row in hitches] if state == 'cannot' else [], next=None)
        if state == 'cannot':
            row = hitches[0] if hitches else None
            return dict(said, piece=row and dict(id=row['id'], name=row['name'], slot=row['slot']), other=row and row['other'], other_id=row and row['other_id'], kind=row['slot'] if row else self.bench.unfilled(), next='plugin' if row and row['why'] == 'plugin_off' else self._helps())
        if state == 'away':
            return dict(said, next='retry')
        if state == 'lost':
            row = next((row for row in self.bench.layers() if row['id'] in self.lost), None)
            return dict(said, piece=row and dict(id=row['id'], name=row['name'], slot=row['slots'][0]), kind=row and row['slots'][0])
        return said

    def _helps(self):
        """What takes away what is in the way of the page's stack: other pieces of the same kinds, or else the level as we made it, where
        that one can be used; 'retry' where neither helps."""
        usual = self.bench.ready_made(self.level if self.level in levels.BUILT_IN else SETS[0])
        if self.bench.mended(usual) is not None:
            return 'mend'
        whole = self.level in levels.BUILT_IN and usual and not self.bench.hitches(usual) and self.bench.unfilled(usual) is None
        return 'restore' if whole else 'retry'

    def mend(self):
        """Take what this computer cannot use out of the way, in one step that undo() takes back."""
        helps = self._helps() if self.bench is not None and (self.bench.hitches() or self.bench.unfilled()) else None
        if helps == 'restore':
            done = self.restore_level(self.level)
            if done:
                self._tell('level_back')
            return done
        if helps != 'mend':
            return False
        usual = self.bench.ready_made(self.level if self.level in levels.BUILT_IN else SETS[0])
        return self._change(lambda: self.bench.mend(usual))

    def turn_on(self, plugin):
        """The launcher's key where a plugin that is off brings a piece. Written down alone: its other parts are of the service, which
        begins with them. (The web page asks the service itself, which knows that a person pressed it: not in ACTIONS.)"""
        from . import plugin_host
        with plugin_host.of(self.folder):
            done = plugin_host.set_disabled(plugin, False, apply=False)
        return done is True

    def _away(self):
        """The place that holds something of the page's stack and is not there (beside_places.away); None when all are there."""
        return next((row['away'] for row in self._needed(self.bench.stack) if row.get('away')), None)

    def _lacking(self, rows, goes_on, all_of_it):
        """How many bytes the disks lack for these rows, one fetched after the other: those that are saved on another disk by the
        room there, the rest of `all_of_it` by the room beside the installation, as is another folder of the same disk."""
        from . import beside_install, fast_pack
        near, far, where = [0, 0], {}, {}       # [bytes, what has to be free for the last of them to begin]; a folder of each other disk
        here = self.places.disk() if self.places is not None else None
        for row in rows:
            size, folder = self._to_write(row, goes_on), row.get('folder')
            disk = near
            if self.places is not None and folder and not self.places.own(folder) and (key := self.places.disk(folder)) != here:
                disk = far.setdefault(key, [0, 0])
                where.setdefault(key, folder)
            all_of_it -= size
            if row.get('kind') == Beside.kind:      # by what is on the disk: a full one did not take all that was received
                size = self._to_write(row, False)
            disk[0] += size
            if row.get('kind') == Beside.kind and size > 1:         # the installer leaves room beside it, more than any download (beside_install.asked)
                disk[1] = max(disk[1], disk[0] - size + beside_install.asked(size, disk is near) - fast_pack.RESERVE)
        near[0] += all_of_it        # what has no row yet
        return sum(filter(None, [self._lacks(max(near)) if near[0] > 0 or not far else None, *(self._lacks(max(disk), where[key]) for key, disk in far.items())])) or None

    def _lacks(self, wanted, folder=None):
        """How many bytes the disk lacks for a download, before it starts; None: it has the room, or it is not known."""
        try:
            return max(0, wanted - (self.places.room(folder) if folder else self.room())) or None if self.room else None
        except OSError:
            return None

    def _loading(self):
        wanted = self._waited()
        rows = sorted((row for row in (self.rows or {}).values() if wanted and row['id'] in wanted['rows']), key=lambda row: wanted['rows'].index(row['id']))
        if not rows or all(row['state'] == 'ready' for row in rows) or any(row['state'] == 'absent' for row in rows):
            return None             # all here, or one is not fetched by anybody (_gone)
        failed = next((row for row in rows if row['state'] == 'failed'), None)
        waits = next((row['reason'] for row in rows if row['reason']), None)
        paused = any(row['state'] == 'paused' for row in rows)
        reason, short = failed['reason'] if failed else waits, None
        full = None if failed or paused else self._full(rows)
        if full:
            failed, reason, short = rows[0], 'disk_space', full
        elif failed and reason == 'disk_space':
            short = self._short(failed['id'])
            if not short and self.room and not self._lacking([dict(row, made=0) for row in rows], True, sum(self._to_write(dict(row, made=0), True) for row in rows)):
                reason = None           # there is room again: it only has to be asked for once more
        return dict(ids=[identity for identity, row in self.rows.items() if row['id'] in wanted['rows']], state='failed' if failed else 'paused' if paused else 'downloading', reason=reason,
                    bytes=sum(self._counted(row) for row in rows), done=sum(row['done'] for row in rows),
                    speed=sum(row['speed'] for row in rows),
                    ours=any(row['id'] in wanted['ours'] for row in rows),      # one asked for elsewhere is not stopped here
                    short=short)

    def _full(self, rows):
        """How many bytes are missing where a disk has nothing left: the download has ended then, and the queue, on a disk that
        takes nothing, still says that it goes on."""
        from .disk_space import free_bytes
        lacks, left, here = {}, [row for row in rows if row['state'] in ('queued', 'downloading')], str(self.sets.path.parent)
        for row in left:
            folder = row.get('folder') or here
            lacks[folder] = lacks.get(folder, 0) + self._to_write(dict(row, made=0), True)
        try:
            free = {folder: free_bytes(folder) for folder in {*lacks, *([here] if left else [])}}
        except (OSError, TypeError):
            return None
        if not any(value is not None and value < NOTHING_LEFT for value in free.values()):
            return None
        return self._lacking([dict(row, made=0) for row in left], True, sum(lacks.values())) or sum(max(0, size - (free[folder] or 0)) for folder, size in lacks.items()) or None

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

    def lost_told(self):
        self._keep(self.sets.told)
