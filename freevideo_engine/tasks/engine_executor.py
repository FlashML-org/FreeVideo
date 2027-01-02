"""The executor that runs the engine itself, without ComfyUI (the interface is tasks/executor.py).

A run is one call of generation.run, the same code the All-in-One node calls inside ComfyUI, so a request gives the
same video either way; only the host differs (EngineHost below). Runs go one at a time, in the order they were
submitted, on this executor's own thread, as ComfyUI's queue runs prompts: generation.run assumes no other
generation runs beside it (the engine lease, the resident worker, the frame preview).

The job store calls state, history, result, progress, position, preview, error, cancel and release under its lock;
they only read this executor's records, under its own short lock. A run's error is worked out on the run's thread
when it ends, so error() reads no files.

Ordinary generations are chains: the job store's chain runner hands each part to engine_chain.EngineChainHost, which
queues it here.
"""
from collections import OrderedDict, deque
import itertools
import json
import logging
import threading
import time
import uuid

from .. import generation, job_record, wait_log
from ..agent import spec as specs


class EngineHost:
    """What generation.run needs, without ComfyUI (see generation.py). Progress goes into the run's record, in the
    shape ComfyUI's progress messages have (comfy_progress.STATE adds the timeline: overall, remaining time)."""

    def __init__(self, executor, record):
        self.executor, self.record = executor, record

    def make_room(self, video, kind='video', **wait):
        # Through the GPU steward, as the node does: the job store asked it before the task started (hold_gpu),
        # and the steps still owed for this request (the picture model, planned beside it, and the warm-up, which
        # this video may wait for) are done here.
        generation.make_room(self.executor.server, video, kind, **wait)

    def progress_bar(self, total):
        return _Bar()

    def say(self, text):
        self.executor._update(self.record, said=text)

    def publish(self, message):
        from ..comfy_progress import STATE
        runner = self.record.get('runner')
        if runner is not None:
            try:   # a chain's own progress, as comfy_progress.publish adds it in ComfyUI. The part is named by its
                # run id (its prompt id): with a card per run several chains run at once and the runner finds the part
                # by it (ChainRunner._find); without it, no part's progress would carry its chain.
                chain = runner.progress(self.record['node'], message, prompt_id=self.record['id'])
                if chain is not None:
                    message = dict(message, chain=chain)
            except Exception:
                logging.debug('[FreeVideo] Chain progress failed', exc_info=True)
        value = STATE.publish(self.record['node'], message)
        self.executor._update(self.record, progress=value)
        notify = self.executor.notify
        if notify is not None:
            try:
                notify('freevideo_progress', value)
            except Exception:   # a page that cannot be told must never stop the video
                logging.debug('[FreeVideo] Progress notification failed', exc_info=True)

    def page_notice(self):
        return ''   # FreeVideo's own pages are the host's pages

    def hand_over(self):
        # Warm-ups stop; the steward's host adapter has no host models to unload in this process.
        from ..steward import STEWARD
        return STEWARD.hand_over()

    def interrupted(self):
        if self.record['cancel'].is_set():
            raise generation.InterruptProcessingException('Cancelled')

    def cancel_requested(self):
        return self.record['cancel'].is_set()

    def output_root(self):
        return self.executor.folders.get_output_directory()

    def request_metadata(self, refine_from, upscale_from=None):
        # The request document the engine writes is the record of this request, beside who asked for it and in which
        # words; no workflow graph to embed.
        return dict(self.record.get('asked') or {}), dict(report_id=None, selected='original'), None

    def chain_finished(self, chain, relative, report_id, continuation):
        runner = self.record.get('runner')
        if runner is not None and chain is not None:
            runner.finished(chain['_prompt_id'], self.record['node'], relative, report_id, continuation)

    def _waiting_in_store(self):
        # Videos the job store has not handed over yet wait there, as Agent videos do beside ComfyUI's queue.
        try:
            return any(row['kind'] == 'generate' and row['status'] == 'waiting' for row in self.executor.owner.active())
        except (AttributeError, TypeError, KeyError):
            return False

    def busy(self):
        return self.executor.busy() or self._waiting_in_store()

    def queued(self):
        return bool(self.executor.snapshot()[1]) or self._waiting_in_store()

    def agent_client(self):
        return str(self.record.get('client') or '').startswith('agent:')

    def warm_notifier(self):
        notify = self.executor.notify
        node = self.record['node']
        def warmed(value):
            if notify is not None:
                notify('freevideo_prewarm', dict(value, node=node))
        return warmed


class _Bar:
    def update_absolute(self, done, total=None):
        pass        # the published message carries done/total


class EngineExecutor:
    name = 'engine'
    local_gpu = True
    # Ordinary generations run as chains through the job store's chain runner, as with ComfyUI.
    chains = True

    def __init__(self, owner, folders, *, server=None, run=None, notify=None, clock=time.time):
        # owner: the job store (its port turns paths into views); folders: output, input and model folders
        # (host.Folders or ComfyUI's folder_paths); server: what FreeVideo's prompt and picture services hang off
        # (they make room for a video); notify(event, data): tells open pages, as ComfyUI's send_sync does, or None.
        self.owner, self.folders, self.server, self.notify, self.clock = owner, folders, server, notify, clock
        self._run = run or generation.run
        self.lock = threading.Lock()
        self.records = {}
        self.waiting = deque()
        self.current = None
        self.wake = threading.Condition(self.lock)
        self.thread = None
        self.serial = itertools.count(1)
        # Where released runs kept their video, by node: the job store reads it after the release (its poll
        # diagnostics). The newest 64 are enough.
        self.reports = OrderedDict()
        # The chain runner whose parts run here (engine_chain.runner sets it).
        self.runner = None
        # Told (record, 'started' | 'ended') on the executor's own thread, outside its lock: FreeVideo's own /prompt
        # (engine_prompt.py) follows its runs this way, as ComfyUI's queue tells its pages.
        self.listeners = []
        # Queued prompt rewrites (queued_rewrite.install_engine): no run starts while a batch of them runs or waits
        # for its turn, nor one that still carries its rewrite.
        self.rewrites = None
        # paused_out(run ids) -> those the paused queue holds, left in line (engine_prompt.PromptQueue sets it).
        self.paused_out = None
        # place(run record, waiting line) -> where in the line a run that is added goes, None for its end (same).
        self.place = None

    # Requests -------------------------------------------------------------------------------------------
    def second_pass(self, node, video):
        """The All-in-One node's inputs for the second pass of a saved preview (spec.upscale_prompt's values)."""
        return dict(_inputs(text='(continues the preview request)', width=1344, height=768, seconds=10., seed=0,
                            two_pass=True, base_steps=8, refine_steps=3, force_regenerate=False, preview=False),
                    refine_from=video)

    def upscale(self, node, video, size):
        """The All-in-One node's inputs for making a finished video larger (size '', 'fast' or '4k';
        spec.upscale_work_prompt's values)."""
        return _inputs(text='(upscales a finished video)', width=1344, height=768, seconds=10., seed=0, two_pass=True,
                       base_steps=8, refine_steps=3, force_regenerate=True, preview=False, refine_from='',
                       upscale_from=video, upscale_to=size)

    def request(self, spec, node, prompt, assets):
        """An ordinary generation is a chain; its snapshot is the same node graph ComfyUI gets (spec.comfy_prompt), and
        the chain host reads each part's inputs back from it (engine_chain.graph_inputs)."""
        graph = specs.comfy_prompt(spec, node, prompt=prompt, assets=assets)
        return graph, graph[node]['inputs']['text']

    def one_run(self, graph, node):
        """The inputs of a request that is one run, no chain (spec.one_run): what a part of a chain is read with."""
        from .engine_chain import graph_inputs
        return graph_inputs(graph, node, self.folders)

    async def submit(self, request, extra=None, *, node=None):
        """Queue one run of generation.run with these inputs; returns its run id. extra: the request's extra data
        (the Agent's job, its client); node: the job store's name for the run (its handle's node)."""
        return self.add(request, extra, node=node)

    def add(self, inputs, extra=None, *, node=None, run_id=None, runner=None, shown=None, named=False):
        """Queue a run; run_id: the chain runner's id for a part (else a new one); runner: that chain runner;
        shown: (graph, extra data) of a run not queued through /prompt, as its row in GET /queue shows them (a chain's
        part: what ComfyUI's queue held for it); named: a video the page queued, which the run's own record names
        (job_record.naming) so one cut off without an end is still listed."""
        run_id = run_id or uuid.uuid4().hex
        record = dict(id=run_id, runner=runner, node=node or 'engine-%d' % next(self.serial), inputs=dict(inputs), state='pending',
                      shown=shown,
                      cancel=threading.Event(), progress=None, said=None, summary=None, video=None, report=None,
                      error=None, queued_at=self.clock(), waits=wait_log.WaitLog(time.monotonic()),
                      client=((extra or {}).get('extra_pnginfo') or {}).get('freevideo_agent', {}).get('client'))
        if isinstance(extra, dict) and extra.get('client_id'):
            record['client'] = extra['client_id']
        if isinstance(extra, dict):
            from .. import page_state
            record['page'] = page_state.clean(extra.get('freevideo_page'))
            record['asked'] = page_state.asked_for(extra)
        if named:
            agent = str(record['client'] or '').startswith('agent:')
            record['job'] = dict(id=run_id, origin='agent' if agent else 'page')
        with self.lock:
            self.records[run_id] = record
            if self.current is not None:
                self._waits_for(run_id, 'cards_busy')
            at = self.place(record, list(self.waiting)) if self.place is not None else None
            self.waiting.insert(len(self.waiting) if at is None else at, run_id)
            self._ensure_thread()
            self.wake.notify_all()
        return run_id

    async def start(self, row):
        """Start a generation task. A second pass is one run and its handle is returned; an ordinary generation is a
        chain, which the job store records on the row (chain_id) as with ComfyUI."""
        return await self.owner.start_generation(row)

    # Runs -----------------------------------------------------------------------------------------------
    def _record(self, handle):
        # A run's own handle is {run_id, node}; a chain part is asked for by the runner's {prompt_id, node}.
        handle = handle or {}
        return self.records.get(handle.get('run_id') or handle.get('prompt_id'))

    def state(self, handle):
        with self.lock:
            record = self._record(handle)
            return 'missing' if record is None else record['state']

    def history(self, handle):
        with self.lock:
            record = self._record(handle)
            if record is None or record['state'] in ('pending', 'running'):
                return None
            return dict(state=record['state'], summary=record['summary'], error=record['error'])

    def result(self, handle, history):
        state = (history or {}).get('state')
        summary = (history or {}).get('summary')
        video = summary.get('video') if isinstance(summary, dict) else None
        return dict(present=history is not None, success=state == 'succeeded',
                    failed=state in ('failed', 'cancelled', 'interrupted'), summary=summary,
                    video=video if isinstance(video, str) else None)

    def error(self, history, handle):
        error = (history or {}).get('error')
        return dict(error) if isinstance(error, dict) else dict(code='generation_failed',
                                                                message='The generation did not finish')

    def cancel(self, handle):
        removed = False
        with self.lock:
            record = self._record(handle)
            if record is None or record['state'] not in ('pending', 'running'):
                return 'finished'
            record['cancel'].set()
            if record['state'] == 'pending':
                self.waiting.remove(record['id'])
                self._end(record, 'cancelled', error=dict(code='cancelled', message='Removed from the queue'))
                removed = True
            else:
                return 'cancelling'
        if removed:
            self._tell(record, 'ended')
        return 'cancelled'

    def position(self, handle):
        with self.lock:
            run_id = (handle or {}).get('run_id')
            return self.waiting.index(run_id) + 1 if run_id in self.waiting else None

    def progress(self, handle):
        with self.lock:
            record = self._record(handle)
            return None if record is None or record['progress'] is None else json.loads(json.dumps(record['progress']))

    def preview(self, handle):
        if (handle or {}).get('chain_id'):
            runner = self.runner
            message = runner.preview(handle['chain_id']) if runner is not None else {}
        else:
            message = self.progress(handle) or {}
        value = {key: message[key] for key in ('report_id', 'frame_preview') if key in message}
        return value or None

    def output(self, node):
        with self.lock:
            report = next((record['report'] for record in self.records.values() if record['node'] == node), None)
            return report if report is not None else self.reports.get(node)

    def release(self, handle, outcome=None):
        """The job store kept the result (or the run failed or was cancelled): forget the run. Idempotent."""
        with self.lock:
            record = self._record(handle)
            if record is not None and record['state'] not in ('pending', 'running'):
                del self.records[record['id']]
                if record['report'] is not None:
                    self.reports[record['node']] = record['report']
                    self.reports.move_to_end(record['node'])
                    while len(self.reports) > 64:
                        self.reports.popitem(last=False)

    def recover(self, handle):
        """After a restart: the engine ran in the process that stopped, so a run the job store still waits for is
        gone. It reads as interrupted (the job store lets it be made again), never as lost."""
        with self.lock:
            run_id = (handle or {}).get('run_id')
            if run_id and run_id not in self.records:
                self.records[run_id] = dict(id=run_id, runner=None, node=(handle or {}).get('node'), inputs={},
                    state='interrupted', cancel=threading.Event(), progress=None, said=None, summary=None,
                    video=None, report=None, client=None, queued_at=self.clock(),
                    error=dict(code='interrupted', retryable=True,
                               message='FreeVideo restarted while this was being made; nothing of it was kept.'))

    # The executor as a whole -----------------------------------------------------------------------------
    def busy(self):
        with self.lock:
            return self.current is not None or bool(self.waiting)

    def snapshot(self):
        with self.lock:
            return ([self.current] if self.current else []), list(self.waiting)

    def at_work(self):
        """A run on a card, or one waiting that may start. busy() also counts what the paused queue holds."""
        running, waiting = self.snapshot()
        if running:
            return True
        aside = self.paused_out(waiting) if waiting and self.paused_out is not None else ()
        return any(run not in aside for run in waiting)

    def shown(self, identities):
        """The (graph, extra data) each named run was added with for GET /queue (EngineExecutor.add), by id."""
        with self.lock:
            return {key: self.records[key].get('shown') for key in identities if key in self.records}

    # The run thread -------------------------------------------------------------------------------------
    def _ensure_thread(self):
        if self.thread is None or not self.thread.is_alive():
            self.thread = threading.Thread(target=self._loop, name='FreeVideo engine executor', daemon=True)
            self.thread.start()

    def _loop(self):
        try:
            while True:
                with self.lock:
                    while not self.waiting:
                        # A run added while the wait was timing out is seen here, before the thread leaves.
                        if not self.wake.wait(timeout=60) and not self.waiting:
                            self.thread = None
                            return
                    line = list(self.waiting)
                aside = self.paused_out(line) if self.paused_out is not None else ()
                head = next((key for key in line if key not in aside), None)
                # Asked even when the pause holds all of the line: each pass moves a batch of rewrites on.
                if self.held(head or line[0]) or head is None:
                    # Asked again shortly (QueuedRewrites.holding, a resume).
                    with self.lock:
                        for key in line:
                            self._waits_for(key, 'paused' if key in aside else 'rewrite')
                        self.wake.wait(timeout=HOLD_SECONDS)
                    continue
                upto = line.index(head) + 1
                with self.lock:
                    if list(self.waiting)[:upto] != line[:upto]:
                        continue   # cancelled or put behind meanwhile: the new line is asked about
                    self.waiting.remove(head)
                    record = self.records[head]
                    self.current = record['id']
                    record.update(state='running', started_at=self.clock())
                    record['waited'] = self._waited(record, 1)
                    for key in self.waiting:
                        self._waits_for(key, 'paused' if key in aside else 'cards_busy')
                self._tell(record, 'started')
                try:
                    self._execute(record)
                finally:
                    with self.lock:
                        self.current = None
                    self._tell(record, 'ended')
        except BaseException:
            # The process is stopping (KeyboardInterrupt, SystemExit): runs still waiting get a new thread.
            with self.lock:
                self.thread = None
                if self.waiting:
                    self._ensure_thread()
            raise

    def _waits_for(self, run_id, reason, **figures):
        """Kept for the run's report (under the lock). It is told beside the queue's work and never stops it."""
        try:
            record = self.records.get(run_id)
            if record is not None and 'waits' in record:
                record['waits'].note(reason, time.monotonic(), **figures)
        except Exception:
            logging.warning('[FreeVideo] What a video waits for could not be noted', exc_info=True)

    def _waited(self, record, cards):
        try:
            if 'waits' not in record:
                return None
            record['waits'].close(time.monotonic())
            return record['waits'].read(cards)
        except Exception:
            logging.warning('[FreeVideo] What a video waited for could not be read', exc_info=True)
            return None

    def held(self, run_id):
        """Whether queued rewrites hold back this run (the head of the line): a batch runs or waits for its turn, or
        the run still carries its rewrite. Asked outside the executor's lock. When the rewrites cannot be asked, the
        run goes as it is and says it was not rewritten (install_native does the same)."""
        rewrites = self.rewrites
        if rewrites is None:
            return False
        try:
            return bool(rewrites.holding()) or rewrites.carries(run_id)
        except Exception:
            logging.exception('[FreeVideo] Queued prompt rewrites stopped')
            return False

    def retake(self, run_id, inputs):
        """A waiting run's inputs read again from its graph once its queued rewrite was made or given up."""
        with self.lock:
            record = self.records.get(run_id)
            if record is not None and record['state'] == 'pending':
                record['inputs'] = dict(inputs)

    def _execute(self, record):
        host = EngineHost(self, record)
        try:
            from .. import page_state
            with job_record.naming(record.get('job')), page_state.during(record.get('page')), \
                    wait_log.during(record.get('waited')):
                done = self._run(dict(record['inputs'], chain=self._chain(record)), host)
        except BaseException as error:   # noqa: BLE001 - every run ends with a reason
            cancelled = record['cancel'].is_set() or isinstance(error, KeyboardInterrupt) or \
                type(error).__name__ in ('InterruptProcessingException', 'CancelledError')
            if cancelled:
                reason = dict(code='cancelled', message='Cancelled')
            else:
                reason = self._failure(record, error)
                logging.warning('[FreeVideo] Engine run %s failed: %s', record['id'], reason['message'])
            with self.lock:
                self._end(record, 'cancelled' if cancelled else 'failed', error=reason)
            if not isinstance(error, Exception) and not cancelled:
                raise
            return
        with self.lock:   # the summary names the saved video relative to the output folder, as in ComfyUI
            record['report'] = done['output']
            self._end(record, 'succeeded', summary=done['summary'])

    def _failure(self, record, error):
        from ..agent.comfy import run_error
        from ..comfy_progress import REPORTS
        report_id = (record['progress'] or {}).get('report_id')
        with REPORTS.lock:
            run = REPORTS.runs.get(report_id)
        if run is not None:
            record['report'] = run
        from ..failure_details import own_line
        text = str(error).strip() or type(error).__name__
        try:
            found = run_error(self.owner.port, text, run)
        except Exception:   # the reason is best effort; the text alone still says what happened
            found = dict(code='generation_failed', message=text[:4000])
        # A run that kept no exception of its own never got to its worker: the line that gave up here says where.
        line = found.get('raised_at') or own_line(error)
        return dict(found, raised_at=line) if line else found

    def _chain(self, record):
        """The part of a chain this run is (as block_context gives the node in ComfyUI), or None."""
        runner = record['runner']
        if runner is None:
            return None
        chain = runner.context(record['id'], record['node'])
        return dict(chain, _prompt_id=record['id']) if chain is not None else None

    def _end(self, record, state, *, summary=None, error=None):
        record.update(state=state, summary=summary, error=error, finished_at=self.clock())
        if record['runner'] is not None:
            # The chain runner keeps a part's end in its own receipt; the newest 32 ended parts are enough here.
            ended = [key for key, row in self.records.items()
                     if row['runner'] is not None and row['state'] not in ('pending', 'running')]
            for key in ended[:-32]:
                del self.records[key]

    def _tell(self, record, event):
        for listener in list(self.listeners):
            try:
                listener(record, event)
            except Exception:   # a listener never stops a run
                logging.warning('[FreeVideo] Engine run listener failed', exc_info=True)

    def move_first(self, run_id):
        """Put a waiting run at the head of the line; whether it was waiting."""
        with self.lock:
            if run_id not in self.waiting:
                return False
            self.waiting.remove(run_id)
            self.waiting.appendleft(run_id)
            return True

    def _update(self, record, **values):
        with self.lock:
            record.update(values)


def _inputs(**values):
    """The All-in-One node's inputs with its defaults for what a task does not set."""
    inputs = dict(first=None, last=None, references=None, loras=None, conditioning=None, media=None, two_pass=True,
                  force_regenerate=False, base_steps=8, refine_steps=3, preview=False, refine_from='',
                  continue_from='', frames=0, first_frame_reference=False, voice_reference=False, hide_tail=False,
                  step_cache='none', upscale_factor='2', allow_empty_prompt=False, upscale_from='', upscale_to='',
                  fast_mode='none', shown_estimate=None, not_rewritten=False, requested_level=None, region_edit='',
                  attention='', chosen_set='', model='', model_lora='', model_sparse=None, not_used=None,
                  video_model='', video_options=None, fps=None, step_rule='')
    inputs.update(values)
    return inputs


# How often a run held back by queued rewrites asks again (install_native polls ComfyUI's queue as often).
HOLD_SECONDS = .5

_SHARED = []


def pool():
    """The executor that runs on several cards, when this process has made one; None with one card."""
    return _SHARED[0] if _SHARED and getattr(_SHARED[0], 'pooled', False) else None


def release_idle(reason, job=None):
    """Give the card (every card, or with job the ones that job ran on) and the memory back while nothing runs there."""
    from ..video_part import PART
    other = PART.release_idle() if job is None or not PART.active else False       # a video model of its own, on whichever card
    cards = pool()
    if cards is not None:
        answer = cards.release_idle(reason, job)
    else:
        from ..resident_process import OWNER
        answer = OWNER.release_idle(reason)
    if PART.active and job is None and not answer['released']:
        return dict(answer, reason='busy')
    return dict(answer, released=True, reason=reason) if other and answer['reason'] == 'nothing_held' else answer


def shared():
    """This process's engine executor when FreeVideo's own page service is the host (host.own()): made once, for the
    chain routes (comfy_chain.register) and the job store (agent.routes) alike. The GPU steward's host adapter does
    nothing in a process without ComfyUI: there are no host models to unload."""
    if not _SHARED:
        from .. import host
        server = host.server()
        executor = None
        from . import engine_pool
        if engine_pool.wanted():
            # Several cards (the launcher counted them): one run per card, or one card when they cannot start.
            executor = engine_pool.start(server, host.folders(), notify=getattr(server, 'send_sync', None))
        _SHARED.append(executor or EngineExecutor(None, host.folders(), server=server,
                                                  notify=getattr(server, 'send_sync', None)))
    return _SHARED[0]
