"""ComfyUI's /prompt, /queue, /history and /interrupt, served by FreeVideo's own page service.

The creation panel queues a FreeVideo node graph with POST /prompt and follows it through /queue, /history and the
page's event stream, as it does with ComfyUI. When FreeVideo runs without ComfyUI these routes take the same requests
and give the same answers: the graph's FreeVideo · Video + Audio node is read into generation.run's inputs (as the
chain runner's engine host reads a part, tasks/engine_chain.py) and queued in the engine executor, so a graph gives
the same video either way. Only FreeVideo's own nodes run here: a graph with any other node is refused with the reason,
as ComfyUI refuses a node it does not know.

The page hears what ComfyUI would tell it, on the socket of the client that queued the run: executing (node, then
None when the run ends), executed (the result the node shows), execution_success, execution_error and
execution_interrupted; status (the number of runs left) goes to every page. Progress is the engine executor's own
freevideo_progress, as in ComfyUI.

Who may use them: every route takes only this computer (or, with phone access on, its local network) and names this
instance in its Host (agent.access.check, which also refuses a Host another name could rebind). A request that carries
an Origin is a page in a browser: it must come from this instance's own page, and one that changes the queue must also
carry the X-FreeVideo-Canvas header (a page on another site cannot send it without a preflight this server never
answers) and, through the local network's proxy, the proxy's CSRF proof. A request without an Origin (a script, an MCP
client) is not a browser's and needs only the first check.
"""
from collections import OrderedDict
from copy import deepcopy
import itertools
import logging
from pathlib import Path
import threading
import time
import uuid

from . import generation

# Finished runs kept for /history, newest last (ComfyUI keeps 10000; the page reads the last 64 at most).
HISTORY = 256
PATHS = ('', '/api')   # ComfyUI serves every route under /api too
# The one write header every request of FreeVideo's own page carries (app/API.md), the canvas routes' too.
WRITE_HEADER = 'X-FreeVideo-Canvas'
# The nodes a request may hold: the generation node and the two whose values it reads (tasks/engine_chain.py).
NODES = ('FreeVideoGenerate', 'FreeVideoMedia', 'FreeVideoLoRAStack')
class Refused(ValueError):
    """A graph this service does not run: (message, node_errors) in ComfyUI's answer shape."""

    def __init__(self, message, node_errors=None, kind='prompt_outputs_failed_validation'):
        super().__init__(message)
        self.body = dict(error=dict(type=kind, message=message, details='', extra_info={}),
                         node_errors=node_errors or {})


def canonical_id(value):
    """Whether value is a UUID in the canonical lowercase hyphenated form (ComfyUI's validate_job_id)."""
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except ValueError:
        return False


# The extra data keys ComfyUI never shows again (execution.SENSITIVE_EXTRA_DATA_KEYS): a request's sign-in to
# Comfy.org's API nodes. Kept with the run, never in GET /queue or the history.
SENSITIVE_EXTRA = ('auth_token_comfy_org', 'api_key_comfy_org')
# How long, with nothing else to start, a request waits for the task store's video that stood before it before a restart.
FIRST_SECONDS = 120.


def shown_extra(extra):
    """A copy of a run's extra data as /queue and /history show it: without the sensitive keys."""
    return {key: deepcopy(value) for key, value in (extra or {}).items() if key not in SENSITIVE_EXTRA}


def _chain_of(record):
    """The id of the video in parts that this run of the executor is a part of, None for any other run."""
    shown = (record or {}).get('shown') or ({}, {})
    chain = (shown[1] or {}).get('freevideo_chain')
    return chain.get('id') if isinstance(chain, dict) else None


class PromptQueue:
    """The runs queued through /prompt, over one engine executor."""

    def __init__(self, executor, server, folders, *, clock=time.time):
        self.executor, self.server, self.folders, self.clock = executor, server, folders, clock
        # Re-entrant: HostQueue lends it as ComfyUI's `mutex`, and a caller holding that (comfy_progress.cancel_request)
        # reads the queue under it, as it does in ComfyUI.
        self.lock = threading.RLock()
        self.numbers = itertools.count()
        self.rows = {}                  # prompt_id -> queued or running row
        self.others = {}                # run id -> its number in GET /queue, for a run not queued through /prompt
        self.history = OrderedDict()    # prompt_id -> finished entry
        executor.listeners.append(self._heard)
        # The executor leaves out what the paused queue holds of these requests (tasks/queue_hold.py).
        executor.paused_out = self.held_back
        self.keeper = None              # writes this queue down for a restart (kept_queue.py)
        self.cut = []                   # requests that failed only because this service is being ended for one
        # After a restart (kept_queue.py): prompt_id -> ((task id, its chain's id or None), ...) of the task store's videos that
        # stood before it and have not begun again; whether one is still to be made; since when nothing else could start.
        self._after, self._still, self._idle_since = {}, lambda job: False, None
        executor.place = self._placed

    def held_back(self, run_ids):
        """Which of these waiting runs are requests the paused queue holds; a run added without a request (a chain's
        part, the task store's) is none. Takes no lock: the executor asks while PromptQueue may be asking it."""
        from . import setup_under_way
        from .tasks import queue_hold
        if setup_under_way.asked() is not None and not setup_under_way.only_next():         # nothing can be made: all of them stay in line
            self._idle_since = None
            return set(run_ids)
        found = [self.rows.get(key) for key in run_ids]
        paused = set(queue_hold.held(self.server, [(row['number'], row['prompt_id'], row['prompt'], row['extra'])
                                                   for row in found if row is not None]))
        behind = self._waiting_for_others(run_ids)
        if not behind - paused or any(key not in paused and key not in behind for key in run_ids):
            self._idle_since = None
        elif self._idle_since is None:
            self._idle_since = time.monotonic()
        elif time.monotonic() - self._idle_since > FIRST_SECONDS:
            self._after, behind = {}, set()
        return paused | behind

    # Requests ---------------------------------------------------------------------------------------
    def submit(self, body, again=False):
        """POST /prompt: queue the graph; returns ComfyUI's answer, or raises Refused. `again`: a request that was queued
        before a restart, with the acceleration chosen then."""
        if not isinstance(body, dict) or not isinstance(body.get('prompt'), dict):
            raise Refused('No prompt provided', kind='no_prompt')
        generation.clean_prompt(body)
        prompt = body['prompt']
        node = self._node(prompt)
        inputs = prompt[node].get('inputs') or {}
        from . import accel_use, comfy_bridge
        if not again:
            try:
                accel_use.stamp(prompt, node, comfy_bridge.installation_root)
            except accel_use.LevelNotHere as error:
                raise Refused(str(error), kind='level_not_here') from None
        try:
            from .tasks.engine_chain import NeedsComfyUI, graph_inputs
            values = graph_inputs(prompt, node, self.folders)
        except NeedsComfyUI as error:
            raise Refused(str(error), {node: self._node_error(prompt, node, str(error))}) from None
        except ValueError as error:
            raise Refused(str(error), {node: self._node_error(prompt, node, str(error), getattr(error, 'input_name', ''))}) from None
        if values.get('video_model'):
            from . import video_part
            try:
                own = generation.own_video_model(values)
                if own:
                    video_part.check(values['video_model'], values)
            except ValueError as error:
                raise Refused(str(error), {node: self._node_error(prompt, node, str(error), getattr(error, 'input_name', ''))}) from None
        checked = values.get('video_model') and own or generation.validate_inputs(**{key: values[key] for key in (
            'text', 'width', 'height', 'seconds', 'seed', 'continue_from', 'frames', 'two_pass', 'preview',
            'refine_from', 'base_steps', 'refine_steps', 'step_cache', 'upscale_factor', 'allow_empty_prompt',
            'upscale_from', 'upscale_to', 'fast_mode') if key in values})
        if checked is not True:
            raise Refused('Prompt outputs failed validation',
                          {node: self._node_error(prompt, node, str(checked), getattr(checked, 'input_name', ''))})
        identity = body.get('prompt_id') if isinstance(body.get('prompt_id'), str) and body['prompt_id'] else uuid.uuid4().hex
        client = body.get('client_id') if isinstance(body.get('client_id'), str) else None
        extra = deepcopy(body.get('extra_data')) if isinstance(body.get('extra_data'), dict) else {}
        if client:
            extra['client_id'] = client
        number = next(self.numbers)
        row = dict(number=number, prompt_id=identity, prompt=prompt, extra=extra, outputs=[node], node=node,
                   client=client, queued_at=self.clock(), inputs=inputs)
        with self.lock:
            if identity in self.rows or identity in self.history:
                raise Refused('A prompt with this id was already queued', kind='duplicate_prompt_id')
            self.rows[identity] = row
        try:
            self.executor.add(values, extra, node=node, run_id=identity, named=True)
        except BaseException:
            with self.lock:
                self.rows.pop(identity, None)
            raise
        if body.get('front') is True:
            self.executor.move_first(identity)   # ComfyUI's front: ahead of the runs waiting
        self.keep()
        self._status()
        return dict(prompt_id=identity, number=number, node_errors={})

    # Over a restart (kept_queue.py) ----------------------------------------------------------------
    def keep(self):
        """Write the queue down as it is now."""
        if self.keeper is not None:
            self.keeper.save()

    def kept(self):
        """What is written of the queue, in turn order: each request here, and `ahead` for the place of a run that is not one
        (a part of a long video, the task store's)."""
        running, waiting = self.executor.snapshot()
        out = []
        def ahead(**whose):
            if dict(ahead=whose) not in out:
                out.append(dict(ahead=whose))
        with self.lock:
            line = [(row['prompt_id'], row) for row in self.cut] + [(key, self.rows.get(key)) for key in running + waiting]
            for key, row in line:
                if row is None:
                    chain = _chain_of(self.executor.records.get(key))
                    ahead(**(dict(chain=chain) if chain else dict(run=key)))
                elif not row.get('stopping'):           # stopped by the person, only not there yet: it stays stopped
                    for job, _ in self._after.get(key, ()):
                        ahead(job=job)                  # not in line yet itself
                    out.append(dict(prompt_id=row['prompt_id'], prompt=deepcopy(row['prompt']), extra=shown_extra(row['extra']),
                                    client=row['client'], queued_at=row['queued_at']))
        return out

    def put_back(self, row, after=(), still=None):
        """A request that was queued before the restart, at the end of the line under its own id; `after`: the task store's
        videos that stood before it, `still(task id)`: whether one is still to be made. One that cannot be made any more
        (its picture was deleted meanwhile) ends as failed. Never raises."""
        try:
            if after:
                self._still, self._after = still, dict(self._after, **{row['prompt_id']: tuple(after)})
            self.submit(dict(prompt=row['prompt'], prompt_id=row['prompt_id'], client_id=row.get('client'), extra_data=row['extra']), again=True)
            with self.lock:
                if row['prompt_id'] in self.rows and isinstance(row.get('queued_at'), (int, float)):
                    self.rows[row['prompt_id']]['queued_at'] = row['queued_at']
        except Exception as error:   # noqa: BLE001 - the others go on
            logging.warning('[FreeVideo] A waiting video could not be put back in line: %s', type(error).__name__)
            from . import job_record
            job_record.ended(row['prompt_id'], 'video', 'failed', failure='generation_failed', root=self.folders.get_output_directory())

    def _waiting_for_others(self, run_ids):
        """Requests that stood behind a video of the task store before the restart, while that one has not begun again; what
        was queued after them stays behind them. Not for ever: when nothing else could start for a while, they go."""
        if not self._after:
            return set()
        found = set()
        for key in run_ids:
            if key in self.rows and (found or any(self._still(job) for job, _ in self._after.get(key, ()))):
                found.add(key)
        return found

    def _placed(self, record, line):
        """Where in the waiting line a run that is just added goes (EngineExecutor.add), None for its end: a video of the task
        store that begins again takes the place it had. Takes no lock."""
        if not self._after or record['id'] in self.rows:
            return None
        chain = _chain_of(record)
        return next((at for at, key in enumerate(line) if any(behind == chain for _, behind in self._after.get(key, ()))), None)

    def queue(self):
        """GET /queue: rows [number, prompt_id, prompt, extra_data, outputs], running then waiting in turn order.

        Every run of the executor is listed, as every video was in ComfyUI's queue: one queued through /prompt is its
        row; a chain's part the graph and extra data it was added with (its chain's id, the page's client id); another
        run (a canvas or Agent run) a row with its id and no graph. What reads the queue (the launcher's 'busy', the
        page's runs) sees a video in parts and an Agent's run as running."""
        running, waiting = self.executor.snapshot()
        shown = self.executor.shown(running + waiting) if callable(getattr(self.executor, 'shown', None)) else {}
        with self.lock:
            for key in [key for key in self.others if key not in running and key not in waiting]:
                del self.others[key]

            def other(key):
                if key not in self.others:
                    self.others[key] = next(self.numbers)
                prompt, extra = shown.get(key) or ({}, {})
                return [self.others[key], key, deepcopy(prompt), shown_extra(extra), []]

            def rows(ids):
                return [self._row(self.rows[key]) if key in self.rows else other(key) for key in ids]
            return dict(queue_running=rows(running), queue_pending=rows(waiting))

    def read_history(self, identity=None, max_items=None):
        """GET /history[/<id>]: finished runs by prompt id, oldest first, the newest max_items."""
        with self.lock:
            if identity is not None:
                return {identity: deepcopy(self.history[identity])} if identity in self.history else {}
            keys = list(self.history)
            if max_items is not None:
                keys = keys[-max_items:] if max_items > 0 else []
            return {key: deepcopy(self.history[key]) for key in keys}

    def delete(self, identities=(), clear=False):
        """POST /queue {delete: [...]} or {clear: true}: take waiting runs out of the line."""
        with self.lock:
            keys = list(self.rows) if clear else [key for key in identities if key in self.rows]
        running = self.executor.snapshot()[0]
        for key in keys:
            if key not in running:
                self.cancel(key)

    def forget(self, identities=(), clear=False):
        """POST /history {delete: [...]} or {clear: true}: finished runs taken out of the history."""
        with self.lock:
            for key in list(self.history) if clear else identities:
                self.history.pop(key, None)

    def interrupt(self, identity=None):
        """POST /interrupt: stop the running run (only it, or only the named one when it is running)."""
        running = self.executor.snapshot()[0]
        with self.lock:
            targets = [key for key in running if key in self.rows and (identity is None or key == identity)]
        for key in targets:
            self.cancel(key)

    def cancel(self, identity):
        """The executor's answer: 'cancelled', 'cancelling' (it runs, and stops) or 'finished'."""
        answer = self.executor.cancel(dict(run_id=identity))
        if answer == 'cancelling':
            with self.lock:
                if identity in self.rows:
                    self.rows[identity]['stopping'] = True
            self.keep()
        return answer

    def move_first(self, identity):
        """POST /freevideo/queue/first: put a waiting run first ('moved', 'running' or 'missing')."""
        if identity in self.executor.snapshot()[0]:
            return 'running'
        with self.lock:
            if identity not in self.rows:
                return 'missing'
        moved = self.executor.move_first(identity)
        self.keep()
        return 'moved' if moved else 'missing'

    # What the executor says -------------------------------------------------------------------------
    def _heard(self, record, event):
        with self.lock:
            row = self.rows.get(record['id'])
        self._idle_since = None
        if event == 'started' and self._after:
            chain = _chain_of(record) if row is None else ''        # '': none of them has begun
            self._after = {key: left for key, others in self._after.items() if key != record['id']
                           for left in [tuple(one for one in others if one[1] != chain)] if left}
        if row is None:
            self.keep()
            return   # a part of a chain or an Agent's run: not queued through /prompt
        if event == 'started':
            row['started_at'] = self.clock()
            self.keep()
            self._adopt(row, record)
            self._send('execution_start', dict(prompt_id=row['prompt_id'], timestamp=self._ms()), row)
            self._send('executing', dict(node=row['node'], display_node=row['node'], prompt_id=row['prompt_id']), row)
            return
        if event == 'requeued':
            row.pop('started_at', None)     # its card did not take it: it waits again
            self.keep()
            return
        state, summary, error = record.get('state'), record.get('summary'), record.get('error') or {}
        if state != 'succeeded' and not record['cancel'].is_set() and self.keeper is not None and self.keeper.leaving():
            self.cut.append(row)
            return   # it ends with this service, and is made again after the restart
        messages = [['execution_start', dict(prompt_id=row['prompt_id'], timestamp=self._ms(row.get('started_at')))]]
        outputs = {}
        if state == 'succeeded':
            output = self._output(record, summary)
            outputs[row['node']] = output
            self._send('executed', dict(node=row['node'], display_node=row['node'], output=output,
                                        prompt_id=row['prompt_id']), row)
            done = ['execution_success', dict(prompt_id=row['prompt_id'], timestamp=self._ms())]
            status = 'success'
        elif state == 'cancelled':
            done = ['execution_interrupted', dict(prompt_id=row['prompt_id'], node_id=row['node'],
                                                  node_type='FreeVideoGenerate', executed=[], timestamp=self._ms())]
            status = 'error'
        else:
            message = str(error.get('message') or 'The generation did not finish')
            done = ['execution_error', dict(prompt_id=row['prompt_id'], node_id=row['node'],
                                            node_type='FreeVideoGenerate', executed=[], exception_message=message,
                                            exception_type=str(error.get('code') or 'generation_failed'),
                                            traceback=[], current_inputs={}, current_outputs={},
                                            timestamp=self._ms())]
            status = 'error'
        self._send(done[0], done[1], row)
        messages.append(done)
        entry = dict(prompt=self._row(row), outputs=outputs,
                     status=dict(status_str=status, completed=state == 'succeeded', messages=messages),
                     meta={row['node']: dict(node_id=row['node'], display_node=row['node'], parent_node=None,
                                             real_node_id=row['node'])} if outputs else {})
        # As ComfyUI does: the run's end, then its history (its finished-job record written before, so whoever sees it
        # there finds that too), then executing None, at which a page reads the history.
        self._record(row, state, record, summary)   # never raises (job_record.ended)
        with self.lock:
            self.rows.pop(row['prompt_id'], None)
            self.history[row['prompt_id']] = entry
            while len(self.history) > HISTORY:
                self.history.popitem(last=False)
        self.keep()
        self._send('executing', dict(node=None, display_node=None, prompt_id=row['prompt_id']), row)
        self._status()

    def _adopt(self, row, record):
        """A run the page queued becomes a task once it starts (tasks/canvas.py), as the node records it inside
        ComfyUI: listed with every other task while it runs and after, cancelled by its id. Until then the task list
        shows it waiting from this queue (tasks/comfy_waiting.py). Never raises: recording is bookkeeping."""
        from .tasks.canvas import record as recorded
        extra = row.get('extra') if isinstance(row.get('extra'), dict) else {}
        recorded(self.server, row['node'], record.get('inputs') or {}, extra_pnginfo=extra.get('extra_pnginfo'),
                 prompt_id=row['prompt_id'])

    def _output(self, record, summary):
        """The node's result as ComfyUI shows it: the video for the preview, and FreeVideo's summary."""
        from .comfy_assets import saved_video
        output_root = Path(self.folders.get_output_directory()).resolve()
        try:
            images = [saved_video(record['report'], output_root)]
        except (OSError, ValueError, TypeError):
            images = []
        return dict(images=images, animated=[True], freevideo_summary=[deepcopy(summary)])

    def _record(self, row, state, record, summary):
        """The finished-job record (job_record.py), as the node writes it in ComfyUI for a page's run."""
        from . import job_record
        status = dict(succeeded='done', cancelled='cancelled').get(state, 'failed')
        agent = str(row.get('client') or '').startswith('agent:')
        error = record.get('error') or {}
        job_record.ended(row['prompt_id'], 'video', status, origin='agent' if agent else 'page',
                         started_at=row.get('started_at'),
                         result=job_record.library_id((summary or {}).get('video')) if status == 'done' else None,
                         failure=str(error.get('code') or 'error')[:64] if status == 'failed' else None,
                         root=self.folders.get_output_directory())

    # Helpers ----------------------------------------------------------------------------------------
    @staticmethod
    def _node(prompt):
        # Every node is one this service runs: another node is refused by name, never skipped, linked or not.
        others = {key: row.get('class_type') if isinstance(row, dict) else None for key, row in prompt.items()
                  if not isinstance(row, dict) or row.get('class_type') not in NODES}
        if others:
            raise Refused('The request holds nodes FreeVideo does not have', {
                str(key): dict(errors=[dict(type='node_not_supported', message='FreeVideo does not have %s' % (kind or 'This node'),
                                            details='', extra_info={})], dependent_outputs=[], class_type=kind)
                for key, kind in others.items()})
        nodes = [key for key, row in prompt.items() if isinstance(row, dict) and row.get('class_type') == 'FreeVideoGenerate']
        if len(nodes) != 1:
            raise Refused('A request runs one FreeVideo · Video + Audio node' if nodes
                          else 'Prompt has no outputs', kind='prompt_no_outputs' if not nodes else 'prompt_outputs_failed_validation')
        return nodes[0]

    @staticmethod
    def _node_error(prompt, node, message, input_name=''):
        # input_name (input_error): the request's key the page names on its card; none when the refusal names no input.
        return dict(errors=[dict(type='value_not_valid', message=message, details='',
                                 extra_info=dict(input_name=input_name) if input_name else {})],
                    dependent_outputs=[node], class_type=prompt[node].get('class_type'))

    @staticmethod
    def _row(row):
        return [row['number'], row['prompt_id'], deepcopy(row['prompt']), shown_extra(row['extra']), list(row['outputs'])]

    def _ms(self, at=None):
        return int((self.clock() if at is None else at) * 1000)

    def _send(self, event, data, row):
        send = getattr(self.server, 'send_sync', None)
        if callable(send):
            try:
                send(event, data, sid=row.get('client'))
            except Exception:   # a page that cannot be told never stops a run
                logging.debug('[FreeVideo] Could not tell the page %s', event, exc_info=True)

    def _status(self):
        send = getattr(self.server, 'send_sync', None)
        if callable(send):
            running, waiting = self.executor.snapshot()
            try:
                send('status', dict(status=dict(exec_info=dict(queue_remaining=len(running) + len(waiting)))))
            except Exception:
                logging.debug('[FreeVideo] Could not send the queue status', exc_info=True)


class HostQueue:
    """The page service's queue as its host's `prompt_queue`, read the way ComfyUI's PromptQueue is read inside ComfyUI
    (a cleanup keeps what queued runs name, whether runs are left, the jobs list, the monitor), and cancelled or put
    first with the answers comfy_progress.cancel_request and move_request_first give there.

    Every run of the engine executor counts, as every video went through ComfyUI's queue in 0.6: the rows of GET /queue
    (PromptQueue.queue). Only ComfyUI's reading methods and its history removal are here: no heap, put, get or worker loop."""

    def __init__(self, queue):
        self.own = queue

    def get_current_queue(self):
        value = self.own.queue()
        return value['queue_running'], value['queue_pending']

    get_current_queue_volatile = get_current_queue
    current_queue = get_current_queue

    def get_tasks_remaining(self):
        running, waiting = self.own.executor.snapshot()
        return len(running) + len(waiting)

    def get_history(self, prompt_id=None, max_items=None, offset=-1):
        return self.own.read_history(prompt_id, max_items)

    # A deleted creation's record goes from the history (comfy_library._forget_works), read and removed as in ComfyUI.
    @property
    def mutex(self):
        return self.own.lock

    @property
    def history(self):
        return self.own.history

    def delete_history_item(self, prompt_id):
        with self.own.lock:
            self.own.history.pop(prompt_id, None)

    def delete_queue_item(self, function):
        """ComfyUI's: take the first waiting run whose row `function` accepts out of the line; whether one was."""
        for row in self.get_current_queue()[1]:
            if function(row):
                return self.own.cancel(row[1]) == 'cancelled'
        return False

    def _ours(self, prompt_id, node_id):
        """A run queued through /prompt whose FreeVideo node is node_id (ComfyUI's check: that request's node)."""
        with self.own.lock:
            row = self.own.rows.get(prompt_id)
            return row is not None and (node_id is None or str(row['node']) == str(node_id))

    def cancel(self, prompt_id, node_id=None):
        """'cancelled' (taken out of the line), 'cancelling' (running: stopped) or 'finished'. The executor answers
        under its own lock, so a run that starts or ends meanwhile gets the answer for what it is then."""
        if not self._ours(prompt_id, node_id):
            return 'finished'
        return self.own.cancel(prompt_id)

    def move_first(self, prompt_id, node_id=None, protected=lambda prompt_id: False):
        """'moved', 'first' (already), 'running', 'unavailable' (protected) or 'finished'."""
        running, waiting = self.own.executor.snapshot()
        if prompt_id not in waiting or not self._ours(prompt_id, node_id):
            return 'running' if prompt_id in running and self._ours(prompt_id, node_id) else 'finished'
        if protected(prompt_id):
            return 'unavailable'
        if waiting[0] == prompt_id:
            return 'first'
        if self.own.executor.move_first(prompt_id):
            return 'moved'
        # It left the line meanwhile: started, or ended.
        return 'running' if prompt_id in self.own.executor.snapshot()[0] else 'finished'


QUEUE = []


def register():
    from . import host
    server = host.server()
    if server is None or getattr(server, '_freevideo_prompt_routes', False):
        return
    server._freevideo_prompt_routes = True
    from aiohttp import web
    from .tasks import engine_executor
    queue = PromptQueue(engine_executor.shared(), server, host.folders())
    QUEUE[:] = [queue]
    # What reads the host's queue (comfy_progress, comfy_monitor, private_refs, ...) reads this one.
    server.prompt_queue = HostQueue(queue)
    # Queued prompt rewrites are made when their turn comes, before their videos run (one card or several).
    from .queued_rewrite import install_engine
    install_engine(server, queue)

    async def json_body(request):
        try:
            return await request.json()
        except Exception:
            return None

    def answer(value, status=200):
        return web.json_response(value, status=status)

    def allowed(request, *, write):
        """None, or the refusal (403) for a request this instance does not take."""
        from .agent import access
        from .agent.jobs import JobError
        from . import proxy_identity
        try:
            access.check(request, local=True, lan=True)
            if write and 'Origin' in request.headers:
                if request.headers.get(WRITE_HEADER) != '1':
                    raise JobError('page_session_required', 'Write header missing')
                if proxy_identity.trusted(request) and not proxy_identity.check_csrf(request):
                    raise JobError('page_session_required', 'CSRF proof missing')
        except JobError as error:
            return answer(dict(error=dict(type=error.code, message=error.message, details='', extra_info={}),
                               node_errors={}), 403)
        return None

    def guarded(write):
        def wrap(handler):
            async def wrapped(request):
                refused = allowed(request, write=write)
                return refused if refused is not None else await handler(request)
            return wrapped
        return wrap

    for base in PATHS:
        @server.routes.post(base + '/prompt')
        @guarded(write=True)
        async def post_prompt(request):
            body = await json_body(request)
            try:
                import asyncio
                return answer(await asyncio.to_thread(queue.submit, body))
            except Refused as refused:
                return answer(refused.body, 409 if refused.body['error']['type'] == 'level_not_here' else 400)

        @server.routes.get(base + '/prompt')
        @guarded(write=False)
        async def get_prompt(request):
            running, waiting = queue.executor.snapshot()
            return answer(dict(exec_info=dict(queue_remaining=len(running) + len(waiting))))

        @server.routes.get(base + '/queue')
        @guarded(write=False)
        async def get_queue(request):
            return answer(queue.queue())

        @server.routes.post(base + '/queue')
        @guarded(write=True)
        async def post_queue(request):
            body = await json_body(request) or {}
            ids = [key for key in body.get('delete') or [] if isinstance(key, str)]
            queue.delete(ids, clear=body.get('clear') is True)
            return answer({})

        @server.routes.get(base + '/history')
        @guarded(write=False)
        async def get_history(request):
            try:
                count = int(request.query['max_items']) if 'max_items' in request.query else None
            except ValueError:
                count = None
            return answer(queue.read_history(max_items=count))

        @server.routes.get(base + '/history/{prompt_id}')
        @guarded(write=False)
        async def get_history_one(request):
            return answer(queue.read_history(request.match_info['prompt_id']))

        @server.routes.post(base + '/interrupt')
        @guarded(write=True)
        async def post_interrupt(request):
            body = await json_body(request) or {}
            queue.interrupt(body.get('prompt_id') if isinstance(body.get('prompt_id'), str) else None)
            return answer({})
