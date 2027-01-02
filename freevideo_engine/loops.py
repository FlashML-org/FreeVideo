"""Loops: the same video or picture again and again, each time with a new seed, until the person stops it. The service makes the next one
when the last one has ended, so the page may be closed; whatever else was asked for meanwhile goes in between.

One that fails does not end a loop: the next is made all the same. Where one after another fails, the pause before the next grows, and
only the first of them stays listed as failed: a night of them would push what was made out of the finished jobs. A loop goes on by
itself once there is room on the disk again, or the model is back.

    on          `now` is the one being made, None between two
    last        ends with the one being made
    held        the queue would not take the request, with any seed: `error` says why, and the person says when it is tried again
    left        from before FreeVideo was closed, by itself or by the person: the person says whether it goes on

Each is a file of its own, as what waits for a model (later.py); the one being made is written down before it goes to the queue."""
import asyncio
from collections import OrderedDict
from copy import deepcopy
import json
import logging
import secrets
import time
import uuid

from .kept_queue import LOOPS
from .later import KINDS, NAME, PICTURE, UNREADABLE, Full, Kept, NotNow, Refusal, awaits, words

OF = ('video', 'image', 'compose')
STATES = ('on', 'last', 'held', 'left')
BYTES = 64 * 2**20              # what all loops may take of the memory and the disk, as what waits for a model
SEEDS = 2**53                   # the largest the page can count to
PAUSE_SECONDS, LONGEST_SECONDS = 5., 600.       # after one that failed, doubled for each after it
SIGHT_SECONDS = 30.             # one just sent that nothing knows of yet
FREE_BYTES = 2**30              # below this nothing more is begun: a video could not be written whole
LOOK_SECONDS = 2.
FULL_SECONDS = 60.              # between two tries to write on a disk that takes nothing
_LOG = logging.getLogger(__name__)


def inner(value, key):
    value = value.get(key) if isinstance(value, dict) else None
    return value if isinstance(value, dict) else {}


def with_seed(kind, body, seed):
    """The request with this seed, also in the workflow that is kept with the video: made again from there it is the same one."""
    body = deepcopy(body)
    if kind != 'video':
        body['seed'] = seed
        return body
    nodes = inner(inner(inner(body, 'extra_data'), 'extra_pnginfo'), 'workflow').get('nodes')
    for key, node in inner(body, 'prompt').items():
        if not isinstance(node, dict) or node.get('class_type') != 'FreeVideoGenerate' or type(inner(node, 'inputs').get('seed')) is not int:
            continue
        before, node['inputs']['seed'] = node['inputs']['seed'], seed
        for saved in nodes if isinstance(nodes, list) else ():
            values = saved.get('widgets_values') if isinstance(saved, dict) and str(saved.get('id')) == str(key) else None
            if isinstance(values, list) and len(values) > 4 and values[4] == before:      # text, width, height, seconds, seed
                values[4] = seed
    return body


def reason(error):
    """The short code of a refusal (engine_prompt.Refused, image_gen.service.refusal)."""
    said = error.get('error') if isinstance(error, dict) else None
    said = said.get('type') if isinstance(said, dict) else said
    return said if isinstance(said, str) and len(said) <= 64 and said.isidentifier() else None


class Loops(Kept):
    """`send(kind, body, device)` as in later.py. Of the one being made, `name`, and the `job` it became: `job(kind, name)`: that, or None;
    `how(kind, name, job)`: 'queued', 'making', 'good', 'stopped' by the person, 'cut' off for something else, ('bad', a short code), or
    None when nothing knows of it; `cancel(kind, name)`; `clear(kind, name, job)`: it is no longer listed as failed. `stands(row)`: why
    nothing can be made now ('disk', 'model', 'busy' while something is installed or that cannot be told, 'queue' while a picture
    is made or waits that this video would cut off) or None. All but `send` may read
    the disk."""

    def __init__(self, output, send, how, cancel, clear, stands=lambda row: None, job=lambda kind, name: name, *, clock=time.time, monotonic=time.monotonic, changed=lambda: None):
        super().__init__(output, LOOPS, clock, changed)
        self.send, self.how, self.cancel, self.clear, self.stands, self.monotonic = send, how, cancel, clear, stands, monotonic
        self.job, self.stopped, self.tidy = job, OrderedDict(), 0.      # what the person ended; when a full disk is tried again
        self.since, self.next, self.loaded = {}, {}, False      # since when the one being made is on its way; not before then is the next begun
        self.leaving = lambda: False    # FreeVideo is being ended: what is cut off now says nothing of the loop

    def load(self, goes_on=False, devices=True):
        """What an earlier start left. The ones being made then: kept_queue puts them back where the person asked for this restart."""
        with self.turn:
            found = {}
            for path in self.folder.glob('*'):
                if path.suffix == '.tmp':
                    self._unlink(path)
                elif path.suffix == '.json' and NAME.fullmatch(path.stem):
                    row = self._read(path)
                    on = goes_on and (devices or not row.get('device'))
                    if row['state'] == 'last' and not on:       # it had one more to make, and that is cut off
                        self._unlink(path)
                        continue
                    if row['state'] == 'on' and not on:
                        row['state'] = 'left'
                    found[row['id']] = row
            with self.lock:
                self.rows = dict(sorted(found.items(), key=lambda item: item[1]['at']))
                self.since = {name: self.monotonic() for name in found}
            for name in found:
                self._keep(name)

    def _read(self, path):
        from .shared_file import patiently
        try:
            row = json.loads(patiently(lambda: path.read_text(encoding='utf-8')))['row']
            if (row['id'] == path.stem and row['kind'] in OF and row['state'] in STATES and isinstance(row['body'], dict) and type(row['at']) in (int, float)
                    and all(type(row[key]) is int for key in ('round', 'made', 'failed')) and (row['now'] is None or NAME.fullmatch(row['now']))
                    and (row.get('job') is None or isinstance(row['job'], str))):
                return row
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            pass
        _LOG.warning('[FreeVideo] A loop could not be read')
        return dict(id=path.stem, kind='video', body={}, title='', at=self.clock(), state='held', round=0, made=0, failed=0, now=None,
                    error=UNREADABLE, unread=True)

    # The page -----------------------------------------------------------------------------------------------------
    def put(self, name, kind, body, *, title='', view=None, device=False, lacks=None):
        """Begin one. Put a second time, by a page that did not hear the answer, it is the one that is here. Raises OSError when it cannot
        be written down: it is the page's then."""
        if not isinstance(name, str) or not NAME.fullmatch(name) or kind not in OF or not isinstance(body, dict):
            raise ValueError('Not a request')
        if kind == 'video' and with_seed(kind, body, -1) == body:
            raise ValueError('A loop needs a number for the seed')        # each would be the same video
        with self.turn:
            if name in self.stopped:
                return 'removed'
            if name in self.rows:
                return self.rows[name]['state']
            row = dict(id=name, kind=kind, body={key: value for key, value in deepcopy(body).items() if key not in ('front', KINDS[kind])}, title=str(title or '')[:500],
                       view=view if view in ('create', 'edit') else None, at=max([self.clock(), *(other['at'] + .001 for other in self.rows.values())]),
                       state='on', round=0, made=0, failed=0, now=None, **(dict(device=True) if device else {}), **(dict(lacks='own') if lacks == 'own' else {}))
            if sum(len(json.dumps(other)) for other in (*self.rows.values(), row)) > BYTES:
                raise Full()
            self._write(row)
            with self.lock:
                self.rows[name] = row
        self.changed()
        return 'on'

    def shown(self):
        with self.lock:
            return [dict({key: deepcopy(row[key]) for key in ('id', 'title', 'view', 'at', 'state', 'round', 'made', 'failed', 'now', 'why', 'failure', 'error') if row.get(key) is not None},
                         kind='loop', of=row['kind'], **(dict(model=awaits(row)[1]) if awaits(row)[0] == 'image' else {}),
                         **(dict(wait=max(0, round(self.next[row['id']] - self.monotonic()))) if row['now'] is None and row['state'] == 'on' and row['id'] in self.next else {}))
                    for row in self.rows.values()]

    def pictures(self):
        """The pictures these are made from stay where they are. None before the list was read."""
        with self.lock:
            return {name for row in self.rows.values() if awaits(row)[0] == 'image' for name in words(row['body']) if PICTURE.fullmatch(name)} if self.loaded else None

    def making(self):
        """The one each loop is making, also the one it was making as FreeVideo ended."""
        with self.lock:
            return {row['now'] for row in self.rows.values() if row['now'] is not None}

    def stop(self, name, at_once=False):
        """The person ends it: after the one being made, or that one with it. One that only waits in the line has not begun, and goes."""
        with self.turn:
            if isinstance(name, str) and NAME.fullmatch(name):
                self.stopped[name] = None               # a request of a page to begin it may still be on its way
                while len(self.stopped) > 1000:
                    self.stopped.popitem(last=False)
            row = self.rows.get(name)
            if row is None:
                return False
            how = self._how(row)
            if how == 'making' and not at_once:
                self._set(name, state='last')
            else:
                if how in ('making', 'queued'):
                    self.cancel(row['kind'], row['now'])
                self._gone(name)
        self.changed()
        return True

    def go_on(self, names):
        with self.turn:
            on = [name for name in dict.fromkeys(names) if name in self.rows and self.rows[name]['state'] in ('left', 'held') and not self.rows[name].get('unread')]
            for name in on:
                row = self.rows[name]
                how = self._how(row)
                self.next.pop(name, None)
                self._set(name, now=row['now'] if how in ('queued', 'making') else None, job=row.get('job') if how in ('queued', 'making') else None, made=row['made'] + (how == 'good'))
                self._set(name, state='on', error=None, failure=None, why=None, failed=0)
        if on:
            self.changed()
        return on

    def _set(self, name, **values):
        with self.lock:
            self.rows[name] = {key: value for key, value in dict(self.rows[name], **values).items() if value is not None or key == 'now'}
        self._keep(name)

    def _gone(self, name):
        with self.lock:
            self.rows.pop(name, None)
            self.since.pop(name, None)
            self.next.pop(name, None)
        self._keep(name)

    def going(self):
        """Whether one goes on by itself; and whether that is now, not only once there is room on the disk or the model is back."""
        with self.lock:
            on = [row for row in self.rows.values() if row['state'] in ('on', 'last')]
            return bool(on), any(not row.get('why') for row in on)

    # The service --------------------------------------------------------------------------------------------------
    def _how(self, row):
        return self.how(row['kind'], row['now'], row.get('job')) if row['now'] is not None else None

    def _again(self, row):
        """The one being made was cut off, for a video or by a restart: it is made again, and says nothing of the loop."""
        self._set(row['id'], now=None, job=None, round=row['round'] - 1, again=True if row['state'] == 'last' else None)

    def cut_off(self, now):
        """The start of the service found what it was making cut off."""
        with self.turn:
            for row in [row for row in self.rows.values() if row['now'] == now]:
                self._again(row)

    def _ended(self, row, how):
        """What the one that was being made says of the loop."""
        name, why = row['id'], how[1] if isinstance(how, tuple) else None
        if how == 'cut':
            self._clear(row)
            self._again(row)
        elif how == 'stopped' or row['state'] == 'last':
            self._gone(name)
        elif how == 'good':
            self.next.pop(name, None)
            self._set(name, now=None, job=None, made=row['made'] + 1, failed=0, failure=None)
        else:
            self._pause(row)
            self._set(name, now=None, job=None, failed=row['failed'] + 1, failure=why)
            if row['failed'] and why == row.get('failure'):
                self._clear(row)
        return True

    def _clear(self, row):
        try:
            self.clear(row['kind'], row['now'], row.get('job'))
        except Exception:  # noqa: BLE001 - it stays listed
            _LOG.warning('[FreeVideo] One that ended without a result stays listed', exc_info=True)

    def _pause(self, row):
        self.next[row['id']] = self.monotonic() + min(LONGEST_SECONDS, PAUSE_SECONDS * 2 ** min(row['failed'], 20))

    def _step(self, name):
        """Look at the one being made; the next one to send, or whether anything changed."""
        with self.turn:
            row = self.rows.get(name)
            if row is None or row['state'] not in ('on', 'last') or self.leaving():
                return False
            if row['now'] is not None:
                how = self._how(row)
                if how in ('queued', 'making') or how is None and self.monotonic() - self.since.get(name, 0) < SIGHT_SECONDS:
                    return False
                return self._ended(row, how or ('bad', None))
            if row['state'] == 'last' and not row.get('again'):
                self._gone(name)
                return True
            if self.monotonic() < self.next.get(name, 0):
                return False
            why = self.stands(row)
            if why is not None:
                if why != row.get('why'):
                    self._set(name, why=why)
                    return True
                return False
            now = str(uuid.uuid4())
            body = row['body'] if not row['round'] else with_seed(row['kind'], row['body'], secrets.randbelow(SEEDS))
            going = {key: value for key, value in dict(row, now=now, round=row['round'] + 1).items() if key not in ('why', 'again')}
            try:
                self._write(going)      # first: after a power cut it is known what was on its way
            except OSError:
                self.next[name] = self.monotonic() + FULL_SECONDS
                if row.get('why') == 'disk':
                    return False
                _LOG.warning('[FreeVideo] A loop waits, because the disk does not take down what it makes next', exc_info=True)
                with self.lock:
                    self.rows[name] = dict(row, why='disk')
                return True
            with self.lock:
                self.rows[name], self.since[name] = going, self.monotonic()
            return dict(kind=row['kind'], body=dict(deepcopy(body), **{KINDS[row['kind']]: now}), device=row.get('device') is True, now=now)

    def _not_taken(self, name, now, error=None):
        """The queue takes nothing at this moment (no `error`), or never this one."""
        with self.turn:
            row = self.rows.get(name)
            if row is None or row['now'] != now:
                return
            if row['state'] == 'last':
                self._gone(name)
            elif error is None:
                self.next[name] = self.monotonic() + PAUSE_SECONDS
                self._set(name, now=None, round=row['round'] - 1)
            elif row['round'] > 1:                      # it was taken before, with another seed: that is not the request's fault
                self._pause(row)
                self._set(name, now=None, failed=row['failed'] + 1, failure=reason(error))
            else:
                self._set(name, now=None, round=row['round'] - 1, state='held', error=error)

    def _sent(self, name, going):
        """The queue has it: the job it became, by which it is found again after a restart. Or the person ended the loop meanwhile."""
        with self.turn:
            row = self.rows.get(name)
            if row is None:
                self.cancel(going['kind'], going['now'])
            elif row['now'] == going['now']:
                job = self.job(going['kind'], going['now'])
                if job is not None and job != going['now']:
                    self._set(name, job=job)

    async def look(self):
        """One look at every loop."""
        with self.lock:                 # the one that began last comes last: two loops take turns
            names = sorted(self.rows, key=lambda name: self.since.get(name, 0))
        for name in names:
            try:
                going = await asyncio.to_thread(self._step, name)
                if isinstance(going, dict):
                    try:
                        await self.send(going['kind'], going['body'], going['device'])
                    except NotNow:
                        await asyncio.to_thread(self._not_taken, name, going['now'])
                        continue
                    except Refusal as refused:
                        await asyncio.to_thread(self._not_taken, name, going['now'], refused.body)
                    else:
                        await asyncio.to_thread(self._sent, name, going)
                if going:
                    self.changed()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the others go on, and this one is looked at again
                _LOG.warning('[FreeVideo] A loop could not be looked after', exc_info=True)
                self.next[name] = self.monotonic() + PAUSE_SECONDS
        if self.owed and self.monotonic() >= self.tidy:
            if not await asyncio.to_thread(self.settle):
                self.tidy = self.monotonic() + FULL_SECONDS

    async def run(self):
        while True:
            await self.look()
            await asyncio.sleep(LOOK_SECONDS)
