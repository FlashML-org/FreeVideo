"""The engine executor of FreeVideo's own page service on a computer with several graphics cards (Q-10).

With one card the page service runs every generation in tasks/engine_executor.EngineExecutor, one at a time, and that
does not change (shared() takes this module only when the launcher made the page service the multi-GPU control
process: FREEVIDEO_POOL_CONTROL). Here each card has a worker
process (engine_worker.py) and runs one generation at a time, as each card ran one in 0.6. What 0.6's multi-GPU queue
decides is decided by 0.6's own code:

- which waiting run goes to which free card: gpu_scheduler.Scheduler.dispatch, unchanged: in submission order; a run
  without an estimate waits until nothing runs and then runs alone; one the memory ledger (admission.AdmissionLedger)
  cannot fit waits (others that fit may go first), and starts all the same once nothing runs, its estimate kept for
  whatever asks after it; a chain runs one part at a time;
- the estimate: pool_resources.PromptEnvelope, given the run's inputs as the one-node graph it reads; a run it cannot
  read gets none;
- the card's lease: the worker's engine takes it (comfy_bridge._device_generation_lease);
- nothing is dispatched while the picture service is busy, or the prompt model without a card of its own (auxiliary_busy):
  where a card has nothing on it the prompt model borrows it (borrow) and the others go on;
- a card the person leaves to other programs (use_card, kept in lent-cards.json) takes no new run; what it is making is
  finished, then its models give their memory back. At least one card stays;
- a worker that exits: its card takes nothing more; its run moves to another card once and fails the second time
  (EXITED_AGAIN), a cancelled one ends cancelled, a chain part that reported its end fails; with no card
  left, what waits fails (NO_EXECUTOR) and nothing new is taken (Front._reap_exited, _fail_unplaceable);
- a run whose /run answer was lost is never sent again: the worker is asked to forget it first (engine_worker.py).

Everything else is EngineExecutor's: the records, what the job store, the chain runner and /prompt read, how a run ends.
A run's events come back from its worker in order and are handled by EngineHost, as on one card.
"""
from collections import OrderedDict, deque
from contextlib import contextmanager
from http.client import HTTPException
import itertools
import json
import logging
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener

from .. import comfy_environment, processes
from ..chosen_model import OWN
from ..long_paths import io_path
from ..pool_resources import usual_steps
from .engine_executor import EngineExecutor, EngineHost

_LOG = logging.getLogger(__name__)
POOL_CONTROL = 'FREEVIDEO_POOL_CONTROL'
NO_EXECUTOR = 'No GPU is available: every GPU process has stopped. Restart FreeVideo.'
EXITED_AGAIN = 'The GPU process exited again while running this task, so it was not moved to another GPU'
READY_SECONDS = 60
READ_AGAIN_SECONDS = (3, 10)
RELEASE_SECONDS = 10               # a card's worker stops its idle engine process within this
LENT_FILE = 'lent-cards.json'
USED_JOBS = 64                     # jobs whose cards are remembered (release_gpu_after)
DISPATCH_SECONDS = .5              # Front's poll
EVENT_SECONDS = 1.                 # a lost event poll is asked again after this
# That a run waits for memory is told once it has for this long; the figure then moves this seldom, by this much.
MEMORY_WAIT_SECONDS, MEMORY_FIGURE_SECONDS, MEMORY_FIGURE_BYTES = 2, 5, 214748364      # 0.2 GiB
UNANSWERED_SECONDS = 60            # /freevideo/pool marks a card unanswering after this long without an answer
NUMBERS = ('text', 'width', 'height', 'seconds', 'seed', 'two_pass', 'base_steps', 'refine_steps', 'force_regenerate',
           'preview', 'frames', 'step_cache', 'upscale_factor', 'refine_from', 'continue_from', 'first_frame_reference',
           'voice_reference', 'hide_tail', 'allow_empty_prompt', 'upscale_from')
# Inputs PromptEnvelope does not estimate: a run that sets one gets no estimate (it runs alone, as in 0.6). The other
# inputs the page service adds (shown_estimate, not_rewritten, requested_level, not_used, chain) do not change what a run holds.
UNESTIMATED_DEFAULTS = dict(first=None, last=None, references=None, loras=None, conditioning=None,
                            upscale_to='', fast_mode='none', region_edit='')


def wanted():
    """Whether the launcher made this page service the multi-GPU control process (it counted the cards first)."""
    return os.environ.get(POOL_CONTROL) == '1' and not os.environ.get('FREEVIDEO_EXECUTOR_DEVICE')


# PromptEnvelope goes by the kind of a file alone, which it reads from the name.
KINDS = dict(image='a.png', video='a.mp4', audio='a.wav')


def media_rows(media):
    """The frames, pictures, clips and sounds a run was given (comfy_assets.resolve_assets) as the rows PromptEnvelope counts;
    None when there is anything else in it, such as LoRAs."""
    if not isinstance(media, dict) or set(media) - {'first', 'last', 'middle', 'references'}:
        return None
    kinds = ['image' for role in ('first', 'last') if media.get(role)] + ['image' for _ in media.get('middle') or ()]
    kinds += [row.get('kind') for row in media.get('references') or ()]
    return None if any(kind not in KINDS for kind in kinds) else [dict(file=KINDS[kind]) for kind in kinds]


def envelope_graph(inputs):
    """The run as the graph PromptEnvelope reads, or None when it sets something that is not estimated."""
    for key, default in UNESTIMATED_DEFAULTS.items():
        if inputs.get(key, default) not in (default, None, '', [], {}):
            return None
    if (inputs.get('model') not in (None, '', OWN) or inputs.get('model_lora')) and (inputs.get('media') or not usual_steps(inputs)):
        return None                # the estimate is of the installation's own weights
    graph = {'1': dict(class_type='FreeVideoGenerate', inputs={key: inputs[key] for key in NUMBERS if key in inputs})}
    if inputs.get('media'):
        rows = media_rows(inputs['media'])
        if rows is None:
            return None
        graph['2'] = dict(class_type='FreeVideoMedia', inputs=dict(assets=json.dumps(rows)))
        graph['1']['inputs']['media'] = ['2', 0]
    return graph


def auxiliary_busy(server):
    """The prompt model (on no card of its own) or the picture service is working on the GPU."""
    try:
        service = getattr(server, '_freevideo_prompt_vlm', None)
        if service is not None and service.busy() and getattr(service, 'card', None) is None:
            return True
        from ..agent.comfy import ComfyPort
        port = ComfyPort.__new__(ComfyPort)
        port.server = server
        return bool(port.image_busy())
    except Exception:   # an optional service that cannot be read holds nothing back
        _LOG.debug('[FreeVideo] Could not read the GPU helpers', exc_info=True)
        return False


def read_lent(root):
    """The uuids of the cards left to other programs; what cannot be read is none."""
    try:
        cards = json.loads((io_path(root) / LENT_FILE).read_text(encoding='utf-8'))['cards']
    except (OSError, ValueError, KeyError, TypeError):
        return set()
    return {uuid for uuid in cards if isinstance(uuid, str)} if isinstance(cards, list) else set()


class Card:
    """One card's worker process, and how to talk to it (its token goes in a header, never in a log)."""

    def __init__(self, device, port, process, token, log=None):
        self.device, self.port, self.process, self.log = device, port, process, log
        self._token = token
        self.url = 'http://127.0.0.1:%d' % port
        self.answered = time.monotonic()

    def __repr__(self):
        return 'Card(%s)' % self.device.index

    def exited(self):
        return self.process.poll() is not None

    def request(self, path, value=None, timeout=5):
        from ..engine_worker import HEADER
        data = None if value is None else json.dumps(value, default=str).encode('utf-8')
        request = Request(self.url + path, data=data, headers={'Content-Type': 'application/json', HEADER: self._token})
        try:
            with build_opener(ProxyHandler({})).open(request, timeout=timeout) as reply:
                body = reply.read()
        except HTTPError as error:
            body = error.read()
            if error.code not in (409,):
                raise
        except HTTPException as error:   # the worker went while it answered (IncompleteRead): an answer that was lost
            raise ConnectionError('The answer broke off: %s' % type(error).__name__) from error
        self.answered = time.monotonic()
        return json.loads(body) if body else None


class Cards:
    """The worker processes, one per card."""

    def __init__(self, devices, folders, *, start_worker=processes.popen, stop_worker=processes.stop):
        self.devices, self.folders = tuple(devices), folders
        self._start_worker, self._stop_worker = start_worker, stop_worker
        self.cards = []

    def environment(self, device, token):
        from ..comfy_environment import EXECUTOR_DEVICE
        from ..engine_worker import TOKEN_ENV
        env = {name: value for name, value in os.environ.items()
               if not name.startswith(('FREEVIDEO_RUNTIME_LOCK_', 'FREEVIDEO_RESIDENT_')) and name != POOL_CONTROL}
        source = str(Path(__file__).resolve().parents[2])
        env.update({'CUDA_VISIBLE_DEVICES': device.uuid, 'CUDA_DEVICE_ORDER': 'PCI_BUS_ID', EXECUTOR_DEVICE: device.uuid,
                    'FREEVIDEO_BACKGROUND_COMPILE': 'off', 'FREEVIDEO_PROMPT_PRESTART': 'off', 'PYTHONUNBUFFERED': '1',
                    TOKEN_ENV: token, 'PYTHONPATH': source + os.pathsep + env.get('PYTHONPATH', '')})
        return env

    def launch(self, device):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
        token = secrets.token_urlsafe(32)
        from .. import paths
        log = paths.data_root() / 'cards' / ('card-%d.log' % device.index)
        log.parent.mkdir(parents=True, exist_ok=True)
        command = [sys.executable, '-u', '-B', '-m', 'freevideo_engine.engine_worker',
                   '--base', self.folders.base_path, '--models', self.folders.models_dir, '--port', str(port)]
        with open(log, 'wb') as output:
            process = self._start_worker(command, cwd=str(Path(__file__).resolve().parents[2]),
                                         env=self.environment(device, token), stdin=subprocess.DEVNULL, stdout=output,
                                         stderr=subprocess.STDOUT, start_new_session=True, supervise=True)
        return Card(device, port, process, token, log)

    def start(self, ready_seconds=READY_SECONDS):
        """The cards whose worker answered as itself; those that did not are stopped (never half-used)."""
        launched = [self.launch(device) for device in self.devices]
        deadline = time.monotonic() + ready_seconds
        ready = []
        for card in launched:
            while True:
                if card.exited():
                    _LOG.warning('[FreeVideo] The worker for GPU %s stopped while starting (see %s)', card.device.index, card.log)
                    break
                try:
                    identity = card.request('/identity', timeout=2)
                    if isinstance(identity, dict) and identity.get('device') == card.device.uuid:
                        ready.append(card)
                    break
                except (OSError, ValueError):
                    if time.monotonic() >= deadline:
                        _LOG.warning('[FreeVideo] The worker for GPU %s did not answer in time', card.device.index)
                        break
                    time.sleep(.1)
        for card in launched:
            if card not in ready:
                self.stop_one(card)
        self.cards = ready
        return ready

    def stop_one(self, card):
        try:
            self._stop_worker(card.process, grace=3)
        except Exception:   # already gone
            _LOG.debug('[FreeVideo] Stopping a card worker', exc_info=True)

    def stop(self):
        for card in list(self.cards):
            self.stop_one(card)


class PooledEngineExecutor(EngineExecutor):
    """EngineExecutor's records and answers, its runs dispatched to the cards' workers by 0.6's scheduler."""
    pooled = True   # the chain runner runs several chains at once (EngineChainHost.concurrent), as with 0.6's front

    def __init__(self, owner, folders, *, scheduler, cards, server=None, notify=None, envelope=None, clock=time.time,
                 auxiliary=None, holding=None, activity=None, root=None, helpers=None):
        super().__init__(owner, folders, server=server, notify=notify, run=lambda *_: None, clock=clock)
        # Reentrant: add() holds it around EngineExecutor.add, which takes it too (the scheduler must have the run
        # before the dispatcher can see it).
        self.lock = threading.RLock()
        self.wake = threading.Condition(self.lock)
        self.scheduler, self.cards = scheduler, {card.device.uuid: card for card in cards}
        self.envelope = envelope
        self.auxiliary = auxiliary or (lambda: auxiliary_busy(server))
        # A batch of queued prompt rewrites holds dispatch (queued_rewrite.QueuedRewrites.holding), when there is one.
        self.holding = holding or self._rewrites_holding
        self.running = []                 # run ids on a card, oldest first
        self._memory_wait = None          # what memory_waits() last told
        self._alone_wait = None           # (run id, since when) of waits_alone()
        self.unavailable = set()          # cards whose worker exited (until the page service restarts)
        self.exits = {}                   # run id -> how its card's worker exits ended it
        self.missed = 0                   # cards the computer has that did not come up when the page service started
        self.closed = False
        self.numbers = itertools.count()
        self.dispatcher = None
        # The register of who uses which card: a run on a card is a video there, from its dispatch to its end.
        if activity is None:
            from .activity import ACTIVITY as activity
        self.activity = activity
        self._holds = {}                  # run id -> its token in the register
        self.used = OrderedDict()         # chain id (else run id) -> the cards its runs went to, newest jobs last
        self.root, self.helpers = root, helpers     # the installation's folder; the card this process's own work uses
        self.lent = read_lent(root) if root is not None else set()     # also cards that are not in the computer now
        self._owed, self._giving = set(), set()     # lent cards whose memory is still to be given back; being asked to
        # The card this process's own models start on now; those they started on before and may still hold.
        self.home, self._left_on, self._moving = helpers, set(), False
        self._set_aside()
        self._left_on.clear()       # nothing is loaded yet

    # Requests -------------------------------------------------------------------------------------------
    def add(self, inputs, extra=None, *, node=None, run_id=None, runner=None, shown=None, named=False):
        """EngineExecutor.add, and the run goes to the scheduler (with no card left, _fail_unplaceable ends it)."""
        from ..gpu_scheduler import Task
        graph = envelope_graph(dict(inputs))
        estimate = None
        if graph is not None and self.envelope is not None:
            try:
                estimate = self.envelope(graph, extra or {})
            except Exception:   # no estimate: it runs alone
                estimate = None
        chain = (extra or {}).get('freevideo_chain') if isinstance(extra, dict) else None
        with self.lock:   # one lock: the dispatcher never sees the run before the scheduler has it
            run_id = super().add(inputs, extra, node=node, run_id=run_id, runner=runner, shown=shown,
                                 named=named)
            record = self.records[run_id]
            record.update(number=next(self.numbers), pool=None, card=None, seen=0,
                          job_key=chain.get('id') if isinstance(chain, dict) and chain.get('id') else run_id)
            self.scheduler.submit(Task(id=run_id, kind='engine', envelope=estimate,
                                       chain_id=chain.get('id') if isinstance(chain, dict) else None,
                                       client_id=record.get('client') or ''))
            if self.waiting[-1] != run_id:      # it took an earlier place
                self.scheduler.reprioritize(list(self.waiting))
        return run_id

    def _ensure_thread(self):
        # The parent's run thread is not used: the dispatcher sends runs to the cards.
        if self.dispatcher is None or not self.dispatcher.is_alive():
            self.dispatcher = threading.Thread(target=self._dispatch_loop, name='FreeVideo card dispatcher', daemon=True)
            self.dispatcher.start()

    def cancel(self, handle):
        with self.lock:
            record = self._record(handle)
            if record is None or record['state'] not in ('pending', 'running'):
                return 'finished'
            record['cancel'].set()
            if record['state'] == 'pending':
                if self.scheduler.cancel(record['id']) != 'queued':
                    return 'cancelling'
                self.waiting.remove(record['id'])
                self._end(record, 'cancelled', error=dict(code='cancelled', message='Removed from the queue'))
                removed = True
            else:
                removed = False
                card = self.cards.get(record.get('card'))
                confirmed = record.get('pool') == 'running'
        if removed:
            self._tell(record, 'ended')
            self._wake()
            return 'cancelled'
        if card is not None and confirmed:
            threading.Thread(target=self._send_cancel, args=(record, card), daemon=True).start()
        # An unconfirmed run is cancelled once its worker says it has it (_reconcile).
        return 'cancelling'

    def _send_cancel(self, record, card):
        """Tell the run's worker to stop it. One that did not hear it is told again on a later pass (_repeat_cancels)."""
        with self.lock:
            run_id = record.get('worker_run')
            if run_id is None or record.get('cancel_told') == run_id or record.get('cancel_sending') == run_id:
                return
            record['cancel_sending'] = run_id
        told = False
        try:
            card.request('/cancel', dict(run_id=run_id))
            told = True
        except (OSError, ValueError):
            _LOG.debug('[FreeVideo] Cancel not delivered to GPU %s', card.device.index, exc_info=True)
        finally:
            with self.lock:
                record['cancel_sending'] = None
                if told:
                    record['cancel_told'] = run_id

    def _give_way(self):
        """Memory is short with a run on it that was tried on less than its estimate: that one stops and waits for a turn
        with nothing beside it (_once_more_alone); the ones that were there first go on."""
        run_id = self.scheduler.give_way()
        if run_id is None:
            return
        with self.lock:
            record = self.records.get(run_id)
            if record is None or record.get('pool') != 'running' or record.get('chain_reported') or record['cancel'].is_set() \
                    or record.get('giving_way') == record.get('worker_run'):
                return
            record['giving_way'] = record['worker_run']     # _repeat_cancels tells its worker
        _LOG.warning('[FreeVideo] Memory is short: run %s stops, and goes on once the other video is done', run_id)

    def _repeat_cancels(self):
        with self.lock:
            left = [(record, self.cards.get(record.get('card'))) for record in (self.records[key] for key in self.running)
                    if record.get('pool') == 'running' and record.get('cancel_sending') is None
                    and (record['cancel'].is_set() or record.get('giving_way') == record.get('worker_run'))
                    and record.get('cancel_told') != record.get('worker_run')]
        for record, card in left:
            if card is not None and not card.exited():
                threading.Thread(target=self._send_cancel, args=(record, card), daemon=True).start()

    def move_first(self, run_id):
        with self.lock:
            if run_id not in self.waiting:
                return False
            self.waiting.remove(run_id)
            self.waiting.appendleft(run_id)
            self.scheduler.reprioritize(list(self.waiting))
            self.wake.notify_all()
            return True

    # The executor as a whole -----------------------------------------------------------------------------
    def accepting(self, taken=()):
        """Whether one more video would find a card: fewer are at hand than there are cards that make videos now. At hand:
        this line's, and `taken`, the chain or run ids of videos that have no run here at the moment. Whether its memory
        fits beside the others is the scheduler's to say. With every worker gone it is taken, to end with that reason."""
        with self.lock:
            if self.closed:
                return False
            here = {self.records[key]['job_key'] for key in (*self.running, *self.waiting)}
            return not set(self.cards) - self.unavailable or len(here | set(taken)) < self.cards_on()

    def cards_on(self):
        """How many graphics cards make videos now: not one left to other programs, borrowed or without its worker."""
        with self.lock:
            return len(set(self.cards) - self.unavailable - self._aside() - self.scheduler.guests())

    def busy(self):
        with self.lock:
            return bool(self.running) or bool(self.waiting)

    def snapshot(self):
        with self.lock:
            return list(self.running), list(self.waiting)

    def release_idle(self, reason, job=None):
        """OWNER.release_idle over the cards: each card's worker gives back what its idle engine process holds, and so
        does this process. job (a chain or run id): only the cards that job's runs went to. released is true only when
        nothing is held on any card asked: an Agent puts its own model there on that word. cards says how each answered."""
        with self.lock:
            asked = [card for uuid, card in self.cards.items() if job is None or uuid in self.used.get(job, ())]
            working = self._working()
        rows, threads = {}, []

        def ask(card):
            rows[card] = self._release_card(card, reason)
        for card in asked:
            if card.device.uuid in working:
                rows[card] = dict(released=False, reason='busy')
            else:
                threads.append(threading.Thread(target=ask, args=(card,), daemon=True))
                threads[-1].start()
        for thread in threads:
            thread.join()
        from ..resident_process import OWNER
        own = OWNER.release_idle(reason)
        with self.lock:
            working = self._working()
        for card in asked:   # a waiting run that went to the card meanwhile holds it again
            if card.device.uuid in working:
                rows[card] = dict(released=False, reason='busy')
        answers = [rows[card] for card in asked] + [own]
        held = next((why for why in ('busy', 'no_answer') if any(row['reason'] == why for row in answers)), None)
        released = held is None and any(row['released'] for row in answers)
        return dict(released=released, reason=held or (reason if released else 'nothing_held'),
                    cards=[dict(rows[card], index=card.device.index, uuid=card.device.uuid) for card in asked])

    def _working(self):
        """Under the lock: the cards a run is on."""
        return {self.records[run_id].get('card') for run_id in self.running}

    @staticmethod
    def _release_card(card, reason):
        try:
            answer = card.request('/release', dict(reason=reason), timeout=RELEASE_SECONDS)
            if isinstance(answer, dict) and isinstance(answer.get('released'), bool):
                return dict(answer, reason=str(answer.get('reason')))
        except (OSError, ValueError):
            pass
        # A worker's end takes its engine process with it (supervised): nothing is held there.
        return dict(released=False, reason='exited' if card.exited() else 'no_answer')

    def held_bytes(self):
        """(memory, graphics memory) bytes the cards' idle engine processes would give back, or None."""
        found = []
        for card in list(self.cards.values()):
            try:
                value = (card.request('/held', timeout=RELEASE_SECONDS) or {}).get('bytes')
            except (OSError, ValueError, AttributeError):
                continue
            if isinstance(value, list) and len(value) == 2:
                found.append(value)
        return (sum(row[0] for row in found), sum(row[1] for row in found)) if found else None

    def close(self):
        with self.lock:
            self.closed = True
            for run_id in list(self._holds):
                self._release(run_id)
            self.wake.notify_all()

    # Cards left to other programs, and the prompt model's -------------------------------------------------
    def _aside(self):
        """Under the lock: the cards in this computer that are left to other programs. When no other card is left to
        work (its worker stopped, or it was taken out), none is: what waits is made on what there is."""
        there = {uuid for uuid in self.cards if uuid not in self.unavailable}
        return there & self.lent if there - self.lent else set()

    def _set_aside(self):
        """Under the lock: the scheduler and this process's own work keep off the lent cards."""
        aside = self._aside()
        self.scheduler.lend(aside)
        self._owed &= aside
        other = next((card.device for uuid, card in self.cards.items() if uuid not in aside
                      and uuid not in self.unavailable), None) if self.helpers in aside else None
        comfy_environment.STAND_IN = other
        home = self.helpers if other is None else other.uuid
        if home != self.home:
            # The next picture is decided for this card: a model that stays on another would be used there all the same.
            self._left_on = (self._left_on | {self.home}) - {home, None}
            self.home = home

    def use_card(self, uuid, use):
        """Leave a card to other programs (use=False) or take it back; kept for the next start."""
        if uuid not in self.cards or type(use) is not bool:
            raise ValueError('Choose one of this computer\'s graphics cards')
        with self.lock:
            lent = self.lent - {uuid} if use else self.lent | {uuid}
            if not use and not {key for key in self.cards if key not in self.unavailable} - lent:
                raise ValueError('Keep at least one graphics card')
            if self.root is not None:
                from ..monitoring import save
                save(Path(self.root) / LENT_FILE, dict(cards=sorted(lent)), durable=True)
            self.lent = lent
            self._set_aside()
            if uuid in self._aside():
                self._owed.add(uuid)
            self._ensure_thread()
            self.wake.notify_all()
        return self.card_rows()

    def _empty_lent(self):
        """Ask the lent cards that make nothing (more) for their memory, each in a thread of its own."""
        with self.lock:
            working, aside = self._working() | self.scheduler.guests(), self._aside()
            self._owed = (self._owed | working) & aside
            ready = [self.cards[uuid] for uuid in self._owed - working - self._giving - self._left_on]
            self._giving.update(card.device.uuid for card in ready)
            left_on, home = set(self._left_on) if not self._moving else set(), self.home
            self._moving = self._moving or bool(left_on)
        if left_on:
            threading.Thread(target=self._move_helpers, args=(left_on, home), name='FreeVideo models moved', daemon=True).start()
        for card in ready:
            threading.Thread(target=self._empty, args=(card,), name='FreeVideo card given up', daemon=True).start()

    def _empty(self, card):
        uuid, gone = card.device.uuid, False
        try:
            gone = self._release_card(card, 'card_lent')['reason'] not in ('busy', 'no_answer')
        except Exception:   # asked again on the next pass
            _LOG.warning('[FreeVideo] GPU %s was not given up', card.device.index, exc_info=True)
        with self.lock:
            self._giving.discard(uuid)
            if gone:                # else asked again after the loop's own pause
                self._owed.discard(uuid)
                self.wake.notify_all()

    def _move_helpers(self, cards, home):
        gone = False
        try:
            gone = self._helpers_left(cards)
        except Exception:   # asked again on the next pass
            _LOG.warning('[FreeVideo] The models on an earlier GPU were not given up', exc_info=True)
        with self.lock:
            self._moving = False
            if gone and self.home == home:      # else they may have started on yet another card meanwhile
                self._left_on -= cards
            if gone:
                self.wake.notify_all()

    def _helpers_left(self, cards):
        """Whether this process's own models are off these cards. Work under way ends first; the next starts on the card
        in use now (comfy_environment.stand_in)."""
        if any(self.activity.busy('image', 'vlm', 'audio', yielding=True, device='local:cuda:' + uuid) for uuid in cards):
            return False
        prompts, pictures = (getattr(self.server, name, None) for name in ('_freevideo_prompt_vlm', '_freevideo_image_gen'))
        if prompts is not None:
            prompts.stop_prestart('card_lent')   # it was started to see one of these cards
        if pictures is not None and pictures.loaded() and not pictures.stop_for_generation(only_idle=True, reason='card_lent'):
            return False
        from ..resident_process import OWNER
        return OWNER.release_idle('card_lent')['reason'] != 'busy'

    @staticmethod
    def _needs(ram):
        """What the work holds of the host memory on a card, from ram(device): a small card leaves more of a model there."""
        from ..admission import Envelope

        def needs(device):
            size = ram(device)
            return Envelope(size, size, 0)
        return needs

    def could_borrow(self, ram):
        return self.scheduler.could_borrow(self._needs(ram))

    @contextmanager
    def borrow(self, kind, ram):
        """A card with nothing on it for one piece of this process's work, its idle models gone, or None: then the card
        is given back first, so the videos go on while the work waits for its turn. Nothing is dispatched to a borrowed
        card; the others go on."""
        uuid = self.scheduler.borrow(self._needs(ram))
        if uuid is None:
            yield None
            return
        token = self.activity.begin(kind, owner=self, device='local:cuda:' + uuid)

        def give_back():
            self.activity.end(token)
            self.scheduler.give_back(uuid)
            self._wake()
        try:
            empty = self._release_card(self.cards[uuid], 'prompt_model')['reason'] not in ('busy', 'no_answer')
        except BaseException:
            give_back()
            raise
        if not empty:
            give_back()
            yield None
            return
        try:
            yield self.cards[uuid].device
        finally:
            give_back()

    def card_rows(self):
        """The cards for Settings: 'busy' or 'idle', 'leaving' while a lent one still makes something or holds its models,
        'lent', 'exited'. last: the only one left, which cannot be given up."""
        with self.lock:
            working, aside, guests = self._working(), self._aside(), self.scheduler.guests()
            on = [uuid for uuid in self.cards if uuid not in aside and uuid not in self.unavailable]
            return [dict(device=uuid, index=card.device.index, name=card.device.name, total_bytes=card.device.total_bytes,
                         use=uuid not in aside, last=on == [uuid],
                         state='exited' if uuid in self.unavailable or card.exited()
                         else 'leaving' if uuid in aside and (uuid in working or uuid in guests or uuid in self._owed or uuid in self._left_on)
                         else 'lent' if uuid in aside else 'busy' if uuid in working else 'idle')
                    for uuid, card in self.cards.items()]

    def card_now(self):
        """The one card the status panel shows: where the oldest work still going is (so it stays the same while a
        second video starts and ends beside it), else the card the next video goes to. None with no card left."""
        place = 'local:cuda:'
        for holder in self.activity.holders():
            if str(holder.get('device')).startswith(place):
                return holder['device'][len(place):]
        if self.activity.busy('image', 'vlm', 'audio', yielding=True):
            return self.home            # this process's own work: pictures, the prompt model, music
        with self.lock:
            aside = self._aside()
            return next((uuid for uuid in self.cards if uuid not in aside and uuid not in self.unavailable), None)

    # Dispatch -------------------------------------------------------------------------------------------
    def _wake(self):
        with self.lock:
            self.wake.notify_all()

    def _dispatch_loop(self):
        """Passes while anything waits or runs (a worker that exits is noticed here), then the thread leaves."""
        while True:
            with self.lock:
                if self.closed:
                    self.dispatcher = None
                    return
                if not self.waiting and not self.running and not self._owed and not self._left_on:
                    # A run added while the wait was timing out is seen here, before the thread leaves.
                    if not self.wake.wait(timeout=60) and not self.waiting and not self.running and not self._owed \
                            and not self._left_on:
                        self.dispatcher = None
                        return
                    continue
            try:
                self.pump()
            except Exception:   # never leaves runs waiting for nothing: tried again
                _LOG.warning('[FreeVideo] Card dispatch pass failed', exc_info=True)
            with self.lock:
                if not self.closed:
                    self.wake.wait(timeout=DISPATCH_SECONDS)

    def _unconfirmed(self):
        return [key for key in self.running if self.records.get(key, {}).get('pool') == 'unconfirmed']

    def pump(self):
        """One pass, in 0.6's order (Front.pump): unconfirmed runs, exited workers, then (unless held) dispatch."""
        for run_id in list(self._unconfirmed()):
            self._reconcile(run_id)
        self._reap_exited()
        self._fail_unplaceable()
        self._give_way()
        self._repeat_cancels()
        self._tell_queued()
        self._empty_lent()
        with self.lock:
            line = list(self.waiting)
        # A batch of queued rewrites, the prompt model without a card of its own or the picture service: nothing starts this pass.
        if not line:
            return []
        if (rewriting := self.holding()) or self.auxiliary():
            with self.lock:
                for key in self.waiting:
                    self._waits_for(key, 'rewrite' if rewriting else 'other_work')
            return []
        aside = set(self.paused_out(line)) if self.paused_out is not None else set()
        assignments, moved = [], False
        with self.lock:
            if self.closed:
                return []
            if aside:   # what arrived since the question waits for the next pass
                aside.update(key for key in self.waiting if key not in line)
            for task, device in self.scheduler.dispatch(skip=aside):
                record = self.records[task.id]
                card = self.cards.get(device.uuid)
                if self._carries(task.id):
                    # Its rewrite comes first, when it reaches the head of the line (Front.pump): nothing was sent.
                    self.scheduler.returned(task.id)
                    moved = True
                    continue
                if card is None or card.exited() or device.uuid in self.unavailable:
                    # Nothing was sent: back for another card (Front.pump).
                    if card is not None:
                        self._mark_unavailable(card)
                    self.scheduler.returned(task.id)
                    moved = True
                    continue
                self.waiting.remove(task.id)
                self.running.append(task.id)
                # Each sending has its own id on the worker: one it was told to forget stays refused, the next is not.
                attempt = record.get('attempt', 0) + 1
                record.update(state='running', started_at=self.clock(), card=device.uuid, pool='submitting',
                              seen=0, attempt=attempt, worker_run='%s.%d' % (task.id, attempt),
                              waited=self._waited(record, len(self.cards)))
                for key in self.running if len(self.running) > 1 else ():
                    self.records[key]['beside'] = True
                self._hold(task.id, device.uuid)
                self.used.setdefault(record['job_key'], set()).add(device.uuid)
                self.used.move_to_end(record['job_key'])
                while len(self.used) > USED_JOBS:
                    self.used.popitem(last=False)
                assignments.append((record, card))
            if moved:   # one handed back joins the scheduler's tail: its turn is kept
                self.scheduler.reprioritize(list(self.waiting))
        for record, card in assignments:
            self._tell(record, 'started')
            threading.Thread(target=self._submit, args=(record, card), name='FreeVideo card run', daemon=True).start()
        # For the reports only, so after every run of this pass is on its way to its card.
        try:
            with self.lock:
                for key, (reason, figures) in self.scheduler.waits(skip=aside).items():
                    self._waits_for(key, reason, **figures)
        except Exception:
            _LOG.warning('[FreeVideo] What the videos wait for could not be noted', exc_info=True)
        return assignments

    def _rewrites_holding(self):
        """A batch of queued prompt rewrites runs or waits for the running videos (queued_rewrite.install_engine)."""
        rewrites = self.rewrites
        if rewrites is None:
            return False
        try:
            return bool(rewrites.holding())
        except Exception:   # the runs go as they are and say they were not rewritten
            _LOG.exception('[FreeVideo] Queued prompt rewrites stopped')
            return False

    def _carries(self, run_id):
        rewrites = self.rewrites
        try:
            return rewrites is not None and rewrites.carries(run_id)
        except Exception:
            _LOG.exception('[FreeVideo] Queued prompt rewrites stopped')
            return False

    def _tell_queued(self):
        """A running run's worker hears when the queue behind it fills or empties (EngineHost.queued, on one card)."""
        with self.lock:
            rows = [self.records[key] for key in self.running if self.records[key].get('pool') == 'running']
        if not rows:
            return
        queued = EngineHost(self, rows[0]).queued()
        for record in rows:
            card = self.cards.get(record.get('card'))
            if card is not None and record.get('queued') is not queued:
                try:
                    card.request('/queued', dict(run_id=record['worker_run'], queued=queued), timeout=2)
                    record['queued'] = queued
                except (OSError, ValueError):
                    pass   # told on a later pass

    def _submit(self, record, card):
        # The chain part as the engine reads it is asked for when it starts, as EngineExecutor._execute asks.
        attempt = record['worker_run']
        if record.get('alone'):     # nothing runs beside it; what the other cards still hold goes back too
            for other in list(self.cards.values()):
                if other is not card and not other.exited():
                    self._release_card(other, 'memory')
        try:
            chain = self._chain(record)
            queued = EngineHost(self, record).queued()
        except Exception as error:   # nothing was sent: it ends here with its reason, and the card takes the next
            _LOG.exception('[FreeVideo] A run could not be prepared for GPU %s', card.device.index)
            # Not under the lock: ending a run tells listeners, which take the prompt queue's lock (queued_rewrite).
            self._finished(record, dict(state='failed', text=str(error).strip() or type(error).__name__), attempt=attempt)
            return
        with self.lock:
            record['_chain'], record['queued'] = chain, queued
        value = dict(run_id=record['worker_run'], node=record['node'], inputs=record['inputs'], chain=chain,
                     client=record.get('client'), queued=queued, job=record.get('job'), asked=record.get('asked'),
                     waited=record.get('waited'))
        try:
            answer = card.request('/run', value)
            state = (answer or {}).get('state')
        except (OSError, ValueError):
            state = None
        with self.lock:
            if state in ('started', 'known'):
                record['pool'] = 'running'
                cancelled = record['cancel'].is_set()
            else:
                # A lost answer does not prove it was not taken: never sent again before the worker forgets it.
                record['pool'] = 'unconfirmed'
                self.wake.notify_all()
                return
        if cancelled:
            self._send_cancel(record, card)
        self._follow(record, card)

    def _reconcile(self, run_id):
        with self.lock:
            record = self.records.get(run_id)
            card = self.cards.get((record or {}).get('card'))
            if record is None or card is None or record.get('pool') != 'unconfirmed':
                return
        if card.exited():
            return   # _reap_exited
        try:
            state = (card.request('/forget', dict(run_id=record['worker_run'])) or {}).get('state')
        except (OSError, ValueError):
            return   # asked again next pass; never sent again meanwhile
        if state in ('running', 'ended'):
            with self.lock:
                record['pool'] = 'running'
            if record['cancel'].is_set():
                self._send_cancel(record, card)
            threading.Thread(target=self._follow, args=(record, card), daemon=True).start()
        elif state == 'forgotten':
            # It never started there: it waits again (on that card, as a retry does), or ends if it was cancelled.
            with self.lock:
                self._back_to_waiting(record)
                cancelled = record['cancel'].is_set()
            if cancelled:
                self.cancel(dict(run_id=run_id))
            else:
                self._tell(record, 'requeued')

    def _hold(self, run_id, uuid):
        """Under the lock: the run is a video on this card (what a picture or dubbing on another card need not wait for)."""
        self._release(run_id)
        self._holds[run_id] = self.activity.begin('video', task=run_id, owner=self, device='local:cuda:' + uuid)

    def _release(self, run_id):
        token = self._holds.pop(run_id, None)
        if token is not None:
            self.activity.end(token)

    def _end(self, record, state, **kwargs):
        self._release(record['id'])
        super()._end(record, state, **kwargs)

    def _back_to_waiting(self, record, alone=False):
        """Under the lock: the run was not started (or its card is gone, or memory did not reach for it beside another);
        it waits again in its turn."""
        self._release(record['id'])
        if record['id'] in self.running:
            self.running.remove(record['id'])
        record.update(state='pending', pool=None, card=None, seen=0, progress=None, worker_run=None,
                      report=None)      # what that try left is not the next one's
        self.scheduler.finished(record['id'], False, retry=True, alone=alone)
        self.waiting.append(record['id'])
        ordered = sorted(self.waiting, key=lambda key: self.records[key].get('number', 0))
        self.waiting = deque(ordered)
        self.scheduler.reprioritize(ordered)
        self.wake.notify_all()

    # A run's events ---------------------------------------------------------------------------------------
    def _follow(self, record, card):
        """Read the run's events in order until it ends, or until its card's worker exits (_reap_exited)."""
        host = EngineHost(self, record)
        worker_run = record.get('worker_run')
        while True:
            with self.lock:
                if record.get('pool') != 'running' or record.get('worker_run') != worker_run:
                    return
                after = record['seen']
            try:
                answer = card.request('/events?run_id=%s&after=%d' % (quote(record['worker_run'], safe=''), after),
                                      timeout=10)
                events = (answer or {}).get('events') or []
            except (OSError, ValueError):
                if card.exited():
                    self._wake()
                    return
                time.sleep(EVENT_SECONDS)
                continue
            for event in events:
                with self.lock:
                    if record.get('pool') != 'running' or record.get('worker_run') != worker_run \
                            or event.get('sequence') != record['seen']:
                        continue
                    record['seen'] += 1
                if self._heard(record, card, host, event):
                    return

    def _heard(self, record, card, host, event):
        """Handle one event as EngineHost does on one card; True once the run ended."""
        kind = event.get('type')
        try:
            if kind == 'publish':
                host.publish(event.get('message') or {})
            elif kind == 'say':
                host.say(event.get('text'))
            elif kind == 'warmed':
                if self.notify is not None:
                    self.notify('freevideo_prewarm', dict(event.get('value') or {}, node=record['node']))
            elif kind == 'chain_finished':
                record['chain_reported'] = True
                host.chain_finished(record.get('_chain'), event.get('relative'), event.get('report_id'),
                                    event.get('continuation'))
            elif kind == 'report':
                # Registered here as REPORTS.register would (the worker's own index write is off: one writer).
                from ..comfy_progress import REPORTS
                output = Path(event['output'])
                with REPORTS.lock:
                    REPORTS.runs[event['token']] = output
                REPORTS._remember(event['token'], output)
        except Exception:   # a page that cannot be told never stops a run
            _LOG.warning('[FreeVideo] A card run event was not handled', exc_info=True)
        if kind != 'ended':
            return False
        self._finished(record, event)
        return True

    def _finished(self, record, event, *, attempt=None):
        state = event.get('state')
        reason = None
        if state != 'succeeded' and not record['cancel'].is_set() \
                and (state == 'failed' or record.get('giving_way') == record.get('worker_run')):
            reason = self._failure(record, RuntimeError(event.get('text') or 'The generation did not finish'))
            if self._once_more_alone(record, reason, attempt):
                self._tell(record, 'requeued')
                self._wake()
                return
        with self.lock:
            # attempt: the run a thread was started for; a later one of the same record has its own thread.
            if record['state'] != 'running' or (attempt is not None and record['worker_run'] != attempt):
                return
            if record['id'] in self.running:
                self.running.remove(record['id'])
            self.scheduler.finished(record['id'], state == 'succeeded')
            record['pool'] = 'ended'
        if state == 'succeeded':
            with self.lock:
                record['report'] = event.get('output')
                self._end(record, 'succeeded', summary=event.get('summary'))
        elif state == 'cancelled' or record['cancel'].is_set():
            with self.lock:
                self._end(record, 'cancelled', error=dict(code='cancelled', message='Cancelled'))
        else:
            with self.lock:
                self._end(record, 'failed', error=reason or self._failure(
                    record, RuntimeError(event.get('text') or 'The generation did not finish')))
        self._tell(record, 'ended')
        self._wake()

    def _once_more_alone(self, record, reason, attempt):
        """A run the computer's memory did not reach for beside another card's waits again, once, for a turn with nothing
        beside it: the estimate that let it start was too low, and the other run goes on as it is."""
        short = (reason.get('system_memory') or reason.get('paging_stop')
                 or record.get('giving_way') is not None and record['giving_way'] == record.get('worker_run'))
        if not short and record.get('report') is not None:
            try:
                left = json.loads(Path(record['report']).with_suffix('.engine.json').read_text('utf-8'))
                short = (left.get('failure') or {}).get('kind') == 'ram_pressure'
            except (OSError, ValueError, AttributeError):
                pass
        with self.lock:
            if not short or not record.get('beside') or record.get('alone') or record.get('chain_reported') \
                    or record['cancel'].is_set() or record['state'] != 'running' \
                    or (attempt is not None and record['worker_run'] != attempt):
                return False
            record['alone'] = True
            _LOG.warning('[FreeVideo] Memory did not reach for run %s beside another; it runs again by itself', record['id'])
            self._back_to_waiting(record, alone=True)
        return True

    # Cards that stop -------------------------------------------------------------------------------------
    def _mark_unavailable(self, card):
        """Under the lock: the card takes nothing more until the page service restarts (Front._mark_unavailable)."""
        if card.device.uuid in self.unavailable:
            return
        self.unavailable.add(card.device.uuid)
        self.scheduler.mark_unavailable(card.device.uuid)
        self._set_aside()
        left = [other for other in self.cards.values() if other.device.uuid not in self.unavailable and not other.exited()]
        _LOG.warning('[FreeVideo] The worker for GPU %s stopped (exit code %s); %s', card.device.index,
                     card.process.poll(), 'its runs move to the other cards' if left else 'no GPU remains')

    def _reap_exited(self):
        """Front._reap_exited: a confirmed exit ends what ran there, or puts it back once."""
        ended, moved = [], []
        with self.lock:
            for card in self.cards.values():
                if card.exited():
                    self._mark_unavailable(card)
            for run_id in list(self.running):
                record = self.records[run_id]
                card = self.cards.get(record.get('card'))
                if card is None or card.device.uuid not in self.unavailable:
                    continue
                self.running.remove(run_id)
                record['pool'] = 'ended'
                cause = 'GPU %s: exit code %s' % (card.device.index, card.process.poll())
                exits = self.exits.setdefault(run_id, [])
                exits.append(cause)
                if record['cancel'].is_set():
                    self.scheduler.finished(run_id, False)
                    self._end(record, 'cancelled', error=dict(code='cancelled', message='Cancelled'))
                    ended.append(record)
                elif record.get('chain_reported'):
                    # Its part already reported its result; running it again would repeat that part.
                    self.scheduler.finished(run_id, False)
                    self._end(record, 'failed', error=dict(code='generation_failed', message='Executor exited'))
                    ended.append(record)
                elif len(exits) > 1:
                    # The run itself is the likely cause: moving it again would take down the next card too.
                    self.scheduler.finished(run_id, False)
                    self._end(record, 'failed', error=dict(
                        code='generation_failed', message='%s (%s).' % (EXITED_AGAIN, ' / '.join(exits))))
                    ended.append(record)
                else:
                    self.running.append(run_id)   # _back_to_waiting takes it out again
                    self._back_to_waiting(record)
                    moved.append(record)
        for record in ended:
            self._tell(record, 'ended')
        for record in moved:
            self._tell(record, 'requeued')

    def _fail_unplaceable(self):
        """Front._fail_unplaceable: once a card is gone, a waiting run no card left can take fails at once."""
        if not self.unavailable:
            return
        ended = []
        with self.lock:
            for run_id in self.scheduler.unplaceable():
                record = self.records.get(run_id)
                if record is None or record['state'] != 'pending' or self.scheduler.cancel(run_id) != 'queued':
                    continue
                if run_id in self.waiting:
                    self.waiting.remove(run_id)
                self._end(record, 'failed', error=dict(code='generation_failed', message=NO_EXECUTOR))
                ended.append(record)
        for record in ended:
            self._tell(record, 'ended')

    # /freevideo/pool ---------------------------------------------------------------------------------------
    def memory_waits(self, now=None):
        """{run id: how much memory the first in line is short of} while a card is free and memory alone holds it: a
        figure to be read, so it comes after a moment and does not follow every small change."""
        first = self._first_beside_a_free_card()
        row = self.scheduler.short_of_memory(first) if first else None
        now, shown = time.monotonic() if now is None else now, self._memory_wait
        if row is None:
            self._memory_wait = None
            return {}
        short = max(0, row['needed_bytes'] - row['free_bytes'])
        if shown is None or shown['run_id'] != first:
            shown = self._memory_wait = dict(run_id=first, since=now, at=now, short=short)
        elif now - shown['since'] < MEMORY_WAIT_SECONDS or (
                now - shown['at'] >= MEMORY_FIGURE_SECONDS and abs(short - shown['short']) >= MEMORY_FIGURE_BYTES):
            shown = self._memory_wait = dict(shown, at=now, short=short)
        return {first: shown['short']} if now - shown['since'] >= MEMORY_WAIT_SECONDS else {}

    def waits_alone(self, now=None):
        """The id of the first run in line while a card is free and it waits only because what is being made has to run alone
        (nobody knows what that one takes, or memory ran out beside another); None otherwise, and in the first moment."""
        first = self._first_beside_a_free_card()
        now = time.monotonic() if now is None else now
        if not first or not self.scheduler.runs_alone():
            self._alone_wait = None
            return None
        seen = self._alone_wait
        if seen is None or seen[0] != first:
            seen = self._alone_wait = first, now
        return first if now - seen[1] >= MEMORY_WAIT_SECONDS else None

    def _first_beside_a_free_card(self):
        """The first run in line that no pause holds back, where something is being made and a card has nothing to do."""
        with self.lock:
            line, out = list(self.waiting), self.unavailable | set(self._aside())
            busy = {self.records[key].get('card') for key in self.running}
            free = any(uuid not in busy and uuid not in out for uuid in self.cards)
        if not line or not busy or not free or self.holding():
            return None
        held = self.paused_out(line) if self.paused_out is not None else ()
        return next((key for key in line if key not in held), None)

    def status(self):
        now = time.monotonic()
        with self.lock:
            running = {self.records[key].get('card') for key in self.running}
            rows = [dict(device=card.device.uuid, index=card.device.index,
                         state='exited' if card.device.uuid in self.unavailable or card.exited()
                         else 'unanswering' if uuid in running and now - card.answered > UNANSWERED_SECONDS
                         else 'busy' if uuid in running else 'idle')
                    for uuid, card in self.cards.items()]
            busy = bool(self.running or self.waiting)
            for row in rows:
                if row['state'] == 'idle' and row['device'] in self._aside():
                    row['state'] = 'lent'
            # Why a run waits although a card is free: what it needs of the computer's memory, and what is free of it.
            short = [dict(run_id=key, reason='memory', **row) for key in self.waiting
                     if (row := self.scheduler.short_of_memory(key))]
        return dict(confirmed=True, busy=busy, workers=rows, dispatch='pool', **({'waiting': short} if short else {}))


def read_devices(sleep=time.sleep):
    """The eligible cards, read again after a short wait while fewer than two show."""
    from ..gpu_pool import eligible_devices
    devices, tries = eligible_devices(), 1
    for wait in READ_AGAIN_SECONDS:
        if len(devices) >= 2:
            break
        sleep(wait)
        devices, tries = eligible_devices(), tries + 1
    return devices, tries


def start(server, folders, *, notify=None, cards_factory=Cards, sleep=time.sleep, envelope_root=None):
    """The pooled executor, or None when the cards or their workers cannot run it: the page service then uses one
    card (EngineExecutor), and /freevideo/pool
    says why. Decided once, when the page service starts."""
    from ..gpu_pool import pool_allowed
    reason, found, tries = None, 0, 0
    if not pool_allowed():
        reason = 'switched_off'
    else:
        devices, tries = read_devices(sleep)
        found = len(devices)
        if found < 2:
            reason = 'no_card_read' if not devices else 'one_card'
    if reason is None:
        cards = cards_factory(devices, folders)
        ready = cards.start()
        if len(ready) < 2:
            cards.stop()
            reason, found = 'workers_not_ready', len(ready)
    if reason is not None:
        _single(server, reason, found, tries)
        return None
    from ..admission import AdmissionLedger
    from ..gpu_scheduler import Scheduler
    from ..pool_resources import PromptEnvelope, WorkerMemory, probe_host_memory
    ready_devices = [card.device for card in ready]
    if envelope_root is None:
        from ..comfy_bridge import installation_root
        envelope_root = installation_root()
    held = WorkerMemory(lambda: {card.device.uuid: card.process.pid for card in ready if not card.exited()})
    executor = PooledEngineExecutor(None, folders, scheduler=Scheduler(ready_devices, AdmissionLedger(probe_host_memory, held)),
                                    cards=ready, server=server, notify=notify,
                                    envelope=PromptEnvelope(envelope_root, ready_devices), root=envelope_root,
                                    helpers=_installed_card(envelope_root))
    executor.missed = len(devices) - len(ready)
    _routes(server, executor.status, executor.card_rows)
    app = getattr(server, 'app', None)
    if app is not None:
        async def stopped(app):
            import asyncio
            executor.close()
            await asyncio.to_thread(cards.stop)
        app.on_cleanup.append(stopped)
    _LOG.info('[FreeVideo] One generation per card on %d graphics cards.', len(ready))
    return executor


def _installed_card(root):
    """The card the installation names: this process's own work (pictures, the prompt model, music) uses it."""
    try:
        return json.loads((io_path(root) / 'machine.json').read_text(encoding='utf-8')).get('gpu_uuid')
    except (OSError, ValueError, AttributeError):
        return None


def choose_card(uuid, use):
    from .engine_executor import pool
    cards = pool()
    if cards is None:
        raise ValueError('This computer generates on one graphics card')
    return dict(cards=cards.use_card(uuid, use))


def _single(server, reason, found, tries):
    _LOG.warning('[FreeVideo] Several graphics cards were expected, but %s (%d card(s), %d read(s)); generating on one '
                 'card. Restart FreeVideo to use every card.', reason, found, tries)
    # No longer the process that only hands runs out: without this every run here is refused (comfy_bridge.generate).
    os.environ.pop(POOL_CONTROL, None)
    if server is not None:
        server._freevideo_pool_fallback = dict(reason=reason, cards=found, reads=tries)

    def status():
        from . import engine_executor
        executor = engine_executor._SHARED[0] if engine_executor._SHARED else None
        busy = bool(executor is not None and executor.busy())
        return dict(confirmed=True, busy=busy, workers=[], dispatch='single', reason=reason)
    _routes(server, status)


def _routes(server, status, cards=lambda: []):
    routes = getattr(server, 'routes', None)
    if routes is None or getattr(server, '_freevideo_pool_route', False):
        return
    server._freevideo_pool_route = True
    from aiohttp import web

    @routes.get('/freevideo/pool')
    async def pool(request):
        import asyncio
        return web.json_response(await asyncio.to_thread(status), headers={'Cache-Control': 'no-store'})

    @routes.get('/freevideo/cards')
    async def card_list(request):
        return web.json_response(dict(cards=cards()), headers={'Cache-Control': 'no-store'})
