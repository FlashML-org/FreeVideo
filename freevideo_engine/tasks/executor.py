"""The executor of a generation task: what runs it once the job store has decided it is next.

Today the only executor is ComfyUI: a task becomes a ComfyUI prompt (a graph with the All-in-One node), and its
state, result and cancellation are read from ComfyUI's queue and history. Step two of leaving ComfyUI adds an
executor that runs the engine directly; the job store only talks to this interface, so that change stays here.

A handle names one run in its executor. For ComfyUI it is the job row's existing "comfy" record,
{prompt_id, node}, so saved jobs read the same before and after this interface.

Properties: name (rows record it; 'comfy' when absent), local_gpu (runs on this computer's GPU), chains (ordinary
generations run as chains through the job store's chain runner; absent: the executor keeps every run itself).

state, history, result, progress, position, preview, cancel, resume and release are called while the job store
holds its lock, and recover while it starts: none of them may wait on a network or a disk. Reads come from the
executor's own cache; an executor that has to fetch a result does it on its own thread, and until the file is
here state is 'running' and result's present is False. Actions are handed to the executor's own thread and
return at once: cancel returns 'cancelling'; resume returns the new handle and subscribes again later; recover
only notes that it must reconnect. release must not lose the acknowledgement once it has returned (the job
store then notes released_at): a remote executor appends one small record to its own pending list on disk and
fsyncs it (the only local write any of these methods may make; none may wait on a network), then sends and
retries it from its own thread, and a new executor sends whatever is still pending.

Methods (ComfyExecutor):
    await start(row)                         -> start a generation task; the executor records its handle on the row
    second_pass(node, video)                 -> request for the second pass of a saved preview
    upscale(node, video, size)               -> request to make a finished video larger ('' | 'fast' | '4k')
    request(spec, node, prompt, assets)      -> (request, prompt text the engine will read)
    await submit(request, extra)             -> run id (with node: the handle)
    state(handle)                            -> 'pending' | 'running' | 'missing' | 'unreachable' | other (finished)
                                                'unreachable': the executor cannot be asked now (keep waiting);
                                                'missing': it no longer knows the run. ComfyUI is never unreachable.
    history(handle)                          -> what the finished run left, or None
    result(handle, history)                  -> dict(present, success, failed, summary, video)
    release(handle, outcome)                 -> after the result is kept, or on failure or cancel; outcome is the
                                                row's final status ('succeeded', 'failed', 'cancelled', ...);
                                                idempotent (a remote server clears the run then)
    error(history, handle)                   -> dict(code, message) of a failed or cancelled run
    cancel(handle)                           -> 'cancelled' (never started) | 'cancelling' | 'finished'
    position(handle)                         -> place in line, or None
    progress(handle)                         -> newest progress message, or None. Shape: phase or timing_phase,
                                                done/total (steps), overall.fraction, remaining_seconds,
                                                report_id, frame_preview{serial, step, total, frames, ...}
    preview(handle)                          -> {report_id, frame_preview} of the newest frame preview, or None
    output(node)                             -> where the run keeps its report, or None
    Optional, for executors other than ComfyUI: recover(handle) once after a restart (reconnect, ask again;
    unreachable is waiting, not failure) and resume(handle) -> new handle for a failed or interrupted run.
    busy()                                   -> whether anything runs or waits in this executor
    snapshot()                               -> (running run ids, waiting run ids)
"""
from ..agent import spec as specs


class ComfyExecutor:
    name = 'comfy'
    # Runs on this computer's GPU: only such executors take part in the local GPU turns (tasks/activity.py).
    local_gpu = True
    # Ordinary generations run as chains through the job store's chain runner (row chain_id); an executor without
    # it keeps every run itself (row run).
    chains = True
    # Its runs are kept on the row as 'comfy' ({prompt_id, node}) and its rows may name no executor, as before.
    comfy_rows = True

    def __init__(self, owner):
        # The job store that owns this executor; its port is read on every call, so a replaced port is used.
        self.owner = owner

    @property
    def port(self):
        return self.owner.port

    def _scheduler(self):
        get = getattr(self.port, 'scheduler', None)
        return get() if callable(get) else None

    # Requests -------------------------------------------------------------------------------------------
    def second_pass(self, node, video):
        return specs.upscale_prompt(node, video)

    def upscale(self, node, video, size):
        return specs.upscale_work_prompt(node, video, size)

    def request(self, spec, node, prompt, assets):
        graph = specs.comfy_prompt(spec, node, prompt=prompt, assets=assets)
        return graph, graph[node]['inputs']['text']

    async def submit(self, request, extra):
        return await self.port.submit(request, extra)

    # Runs -----------------------------------------------------------------------------------------------
    def state(self, handle):
        return self.port.prompt_state(handle['prompt_id'])

    def history(self, handle):
        return self.port.history(handle['prompt_id'])

    def error(self, history, handle):
        return self.port.generation_error(history, handle['node'])

    def cancel(self, handle):
        return self.port.cancel(handle['prompt_id'], handle['node'])

    def position(self, handle):
        return self.port.position(handle['prompt_id'])

    def progress(self, handle):
        if self._scheduler() is not None:
            return self.port.progress(handle['node'], prompt_id=handle['prompt_id'])
        return self.port.progress(handle['node'])

    def result(self, handle, history):
        """What a finished run left, without ComfyUI's history shape: dict(present, success, failed, summary,
        video). summary is the engine's freevideo_summary; video the saved file relative to the output folder."""
        status = (history or {}).get('status') or {}
        outputs = ((history or {}).get('outputs') or {}).get(handle['node']) or {}
        summary = (outputs.get('freevideo_summary') or [None])[0]
        video = summary.get('video') if isinstance(summary, dict) else None
        if not isinstance(video, str):
            for entries in outputs.values():
                for entry in entries if isinstance(entries, list) else ():
                    if not isinstance(entry, dict) or not isinstance(entry.get('filename'), str):
                        continue
                    candidate = '/'.join(part for part in (entry.get('subfolder'), entry['filename']) if part)
                    if candidate.startswith('FreeVideo/'):
                        video = candidate
                        break
                if video:
                    break
        return dict(present=history is not None, success=status.get('status_str') == 'success',
                    failed=status.get('completed') is False or status.get('status_str') == 'error',
                    summary=summary, video=video if isinstance(video, str) else None)

    def release(self, handle, outcome=None):  # noqa: D401 - outcome: the row's final status
        """Called once the job store has kept the result, or the run failed or was cancelled; called again after a
        restart when it may not have happened, so it must be idempotent. Nothing to give back on this computer."""

    async def start(self, row):
        """Start a generation task (row['spec'] is its request). ComfyUI: a chain for an ordinary generation, a
        prompt for a second pass; the handle is written to the row as before (chain_id or comfy)."""
        await self.owner.start_generation(row)

    def preview(self, handle):
        """The newest frame preview of a run: {report_id, frame_preview} or None. A chain's handle is {chain_id}."""
        try:
            if handle.get('chain_id'):
                runner = self.port.chain_runner()
                message = runner.preview(handle['chain_id']) if runner is not None else {}
            elif handle.get('prompt_id'):
                message = self.progress(handle) or {}
            else:
                return None
        except Exception:   # a preview is optional: a run without one has none
            return None
        value = {key: message[key] for key in ('report_id', 'frame_preview') if isinstance(message, dict) and key in message}
        return value or None

    def output(self, node):
        run_output = getattr(self.port, 'run_output', None)
        return run_output(node) if callable(run_output) else None

    # The executor as a whole -----------------------------------------------------------------------------
    def busy(self):
        return self.port.queue_busy()

    def snapshot(self):
        return self.port.snapshot()


class Unregistered:
    """Stands in for an executor a row names that this job store does not have (not configured, or not yet
    connected): its runs are unreachable, never failed and never released, until the executor is registered."""
    local_gpu = False
    chains = False

    def __init__(self, name):
        self.name = name

    def state(self, handle):
        return 'unreachable'

    def history(self, handle):
        return None

    def result(self, handle, history):
        return dict(present=False, success=False, failed=False, summary=None, video=None)

    def progress(self, handle):
        return None

    def position(self, handle):
        return None

    def output(self, node):
        return None

    def preview(self, handle):
        return None

    def release(self, handle, outcome=None):
        raise RuntimeError('The executor %r is not registered; the run is released when it is' % self.name)

    def cancel(self, handle):
        return 'unreachable'

    async def start(self, row):
        raise RuntimeError('The executor %r is not registered' % self.name)

    def busy(self):
        return False

    def snapshot(self):
        return [], []
