"""One graphics card's runner when FreeVideo's own page service drives several cards (tasks/engine_pool.py).

    python -m freevideo_engine.engine_worker --base <folder> [--models <folder>] --port <port>

The page service starts one per card, as 0.6's control process starts one private ComfyUI per card:
CUDA_VISIBLE_DEVICES and FREEVIDEO_EXECUTOR_DEVICE name the card, so the engine's own processes run there and take
that card's lease (comfy_bridge._device_generation_lease: the machine lease shared, the card's alone). It runs one
generation.run at a time, with its own GPU steward, resident worker and reports: what generation.run assumes of its
process holds here, one per card. What the page hears (progress, a chain part's end, warm-ups) is not handled here: it
goes to the page service as this run's events, in the order it happened, and the page service's EngineHost handles
it there as it does for a run on one card.

Only the page service that started it may use it: it listens on this computer only, every request carries the
X-FreeVideo-Pool header with this start's token (given in the environment, never on the command line or in a log),
and a request with an Origin (a browser's) is refused.

A run's events are read by long polls (GET /events?run_id=&after=): each answer holds the events after the ones the page
service has, so one lost answer loses nothing. A /run whose answer was lost is never sent again: the page service asks
POST /forget, which either names the run (it is here: follow it) or makes sure a late /run of that id is refused (it is
not: it may go to a card again).
"""
import argparse
import hmac
import json
import logging
import os
import threading

from aiohttp import web

TOKEN_ENV = 'FREEVIDEO_POOL_TOKEN'
HEADER = 'X-FreeVideo-Pool'
_LOG = logging.getLogger(__name__)


class Run:
    """One run on this card: its inputs, its cancel, and its events in order (the last is 'ended')."""

    def __init__(self, run_id, node, inputs, chain, client, queued, job=None, asked=None, waited=None):
        self.id, self.node, self.inputs, self.chain, self.client = run_id, node, inputs, chain, client
        self.queued = bool(queued)
        self.job = job if isinstance(job, dict) else None   # the page's request this run is (job_record.naming)
        self.asked = asked if isinstance(asked, dict) else {}   # who asked for it and in which words (page_state.asked_for)
        self.waited = waited        # what it waited for before this card took it (wait_log)
        self.cancel = threading.Event()
        self.events = []
        self.changed = threading.Condition()
        self.reports = set()

    def emit(self, kind, **values):
        with self.changed:
            self.events.append(dict(values, type=kind, sequence=len(self.events)))
            self.changed.notify_all()

    @property
    def ended(self):
        with self.changed:
            return bool(self.events) and self.events[-1]['type'] == 'ended'


class _Bar:
    def update_absolute(self, done, total=None):
        pass        # the published message carries done/total


class WorkerHost:
    """What generation.run needs (generation.py), on a card's worker: the GPU, cancelling and files are this
    process's; what the page hears is sent to the page service as this run's events (its EngineHost handles them)."""

    keeps_part = False      # the page service, which starts pictures and music, could not end a model's process kept here (video_part)

    def __init__(self, run):
        self.run = run

    def make_room(self, video, kind='video', **wait):
        from . import generation
        generation.make_room(None, video, kind, **wait)   # this card's steward: no host models in this process

    def progress_bar(self, total):
        return _Bar()

    def say(self, text):
        self.run.emit('say', text=text)

    def publish(self, message):
        self._report(message)
        self.run.emit('publish', message=message)

    def _report(self, message):
        """A report this run registered here (comfy_progress.REPORTS) is told once, before the message naming it."""
        token = (message or {}).get('report_id') if isinstance(message, dict) else None
        if not isinstance(token, str) or token in self.run.reports:
            return
        from .comfy_progress import REPORTS
        with REPORTS.lock:
            output = REPORTS.runs.get(token)
        if output is not None:
            self.run.reports.add(token)
            self.run.emit('report', token=token, output=str(output))

    def page_notice(self):
        return ''   # FreeVideo's own pages are the host's pages

    def hand_over(self):
        from .steward import STEWARD
        return STEWARD.hand_over()

    def interrupted(self):
        if self.run.cancel.is_set():
            from . import generation
            raise generation.InterruptProcessingException('Cancelled')

    def cancel_requested(self):
        return self.run.cancel.is_set()

    def output_root(self):
        from . import host
        return host.folders().get_output_directory()

    def request_metadata(self, refine_from, upscale_from=None):
        return dict(self.run.asked), dict(report_id=None, selected='original'), None

    def chain_finished(self, chain, relative, report_id, continuation):
        if chain is not None:
            self.run.emit('chain_finished', relative=relative, report_id=report_id, continuation=continuation)

    def busy(self):
        return True   # this run itself; with several cards the engine never assumes the computer is idle

    def queued(self):
        return self.run.queued

    def agent_client(self):
        return str(self.run.client or '').startswith('agent:')

    def warm_notifier(self):
        def warmed(value):
            self.run.emit('warmed', value=value)
        return warmed


def execute(run, generate=None):
    """Run it; its last event says how it ended. The page service works out a failure's reason (its _failure)."""
    from . import generation, job_record, wait_log
    generate = generate or generation.run
    try:
        with job_record.naming(run.job), wait_log.during(run.waited):
            done = generate(dict(run.inputs, chain=run.chain), WorkerHost(run))
    except BaseException as error:   # noqa: BLE001 - every run ends with an event
        cancelled = run.cancel.is_set() or isinstance(error, KeyboardInterrupt) or \
            type(error).__name__ in ('InterruptProcessingException', 'CancelledError')
        text = str(error).strip() or type(error).__name__
        if not cancelled:
            _LOG.warning('[FreeVideo] Run on this card failed: %s', text)
        run.emit('ended', state='cancelled' if cancelled else 'failed', text=None if cancelled else text[:4000])
        return
    run.emit('ended', state='succeeded', summary=done['summary'], output=str(done['output']))


class Worker:
    def __init__(self, device, token, *, generate=None):
        self.device, self.token, self.generate = device, token, generate
        self.lock = threading.Lock()
        self.runs = {}
        self.refused = set()
        self.current = None

    def start(self, value):
        """'started'; 'known' (sent before); 'refused' (forgotten: see forget); 'busy' when a run is under way (the page
        service sends one at a time)."""
        with self.lock:
            if value['run_id'] in self.runs:
                return 'known'
            if value['run_id'] in self.refused:
                return 'refused'
            if self.current is not None and not self.runs[self.current].ended:
                return 'busy'
            run = Run(value['run_id'], value.get('node'), value.get('inputs') or {}, value.get('chain'),
                      value.get('client'), value.get('queued'), value.get('job'), value.get('asked'),
                      value.get('waited'))
            self.runs[run.id] = run
            self.current = run.id
            # Ended runs are kept for /state (an answer the page service did not get); the newest 16 are enough.
            for old in [key for key in self.runs if key != run.id][:-16]:
                del self.runs[old]
        threading.Thread(target=execute, args=(run, self.generate), name='FreeVideo card run', daemon=True).start()
        return 'started'

    def forget(self, run_id):
        """'running' or 'ended' when the run is here; else 'forgotten', and a /run of it is refused from now on."""
        with self.lock:
            run = self.runs.get(run_id)
            if run is None:
                self.refused.add(run_id)
                return 'forgotten'
        return 'ended' if run.ended else 'running'

    def release(self, reason):
        """Give back what this card's idle engine process holds (OWNER.release_idle); a run under way keeps it."""
        with self.lock:
            if self.current is not None and not self.runs[self.current].ended:
                return dict(released=False, reason='busy')
        from .resident_process import OWNER
        return OWNER.release_idle(reason)

    def events(self, run_id, after, wait=2.):
        """The run's events after the first `after`, waiting up to `wait` s for one; None when it is not here."""
        with self.lock:
            run = self.runs.get(run_id)
        if run is None:
            return None
        with run.changed:
            run.changed.wait_for(lambda: len(run.events) > after, timeout=wait)
            return list(run.events[after:])

    def state(self, run_id):
        with self.lock:
            run = self.runs.get(run_id)
        if run is None:
            return dict(state='unknown')
        return dict(state='ended' if run.ended else 'running', events=len(run.events))


def allowed(request, token):
    """None, or the refusal: only the page service that started this worker (its token; never a browser)."""
    if 'Origin' in request.headers:
        return web.json_response(dict(error='origin'), status=403)
    given = request.headers.get(HEADER, '')
    if not token or not hmac.compare_digest(given.encode('utf-8', 'replace'), token.encode('utf-8')):
        return web.json_response(dict(error='token'), status=403)
    return None


def app(worker):
    routes = web.RouteTableDef()

    @web.middleware
    async def guard(request, handler):
        refused = allowed(request, worker.token)
        return refused if refused is not None else await handler(request)

    @routes.get('/identity')
    async def identity(request):
        return web.json_response(dict(device=worker.device, pid=os.getpid()))

    @routes.post('/run')
    async def run(request):
        value = await request.json()
        if not isinstance(value, dict) or not isinstance(value.get('run_id'), str) or not value['run_id']:
            raise web.HTTPBadRequest()
        answer = worker.start(value)
        return web.json_response(dict(state=answer), status=409 if answer in ('busy', 'refused') else 200)

    @routes.post('/forget')
    async def forget(request):
        value = await request.json()
        if not isinstance(value, dict) or not isinstance(value.get('run_id'), str) or not value['run_id']:
            raise web.HTTPBadRequest()
        return web.json_response(dict(state=worker.forget(value['run_id'])))

    @routes.post('/queued')
    async def queued(request):
        value = await request.json()
        with worker.lock:
            target = worker.runs.get(value.get('run_id')) if isinstance(value, dict) else None
        if target is not None:
            target.queued = bool(value.get('queued'))
        return web.json_response({})

    @routes.post('/cancel')
    async def cancel(request):
        value = await request.json()
        with worker.lock:
            target = worker.runs.get(value.get('run_id'))
        if target is None:
            return web.json_response(dict(state='missing'))
        if target.ended:
            return web.json_response(dict(state='done'))
        target.cancel.set()
        return web.json_response(dict(state='running'))

    @routes.post('/release')
    async def release(request):
        import asyncio
        value = await request.json()
        reason = value.get('reason') if isinstance(value, dict) else None
        return web.json_response(await asyncio.to_thread(worker.release, str(reason or 'requested')[:40]))

    @routes.get('/held')
    async def held(request):
        import asyncio
        from .env_clean import own_cache_bytes
        return web.json_response(dict(bytes=await asyncio.to_thread(own_cache_bytes)))

    @routes.get('/state')
    async def state(request):
        return web.json_response(worker.state(request.query.get('run_id', '')))

    @routes.get('/events')
    async def events(request):
        try:
            after = max(0, int(request.query.get('after', '0')))
        except ValueError:
            raise web.HTTPBadRequest() from None
        import asyncio
        found = await asyncio.to_thread(worker.events, request.query.get('run_id', ''), after)
        if found is None:
            raise web.HTTPNotFound()
        return web.json_response(dict(events=found), dumps=lambda value: json.dumps(value, default=str))

    application = web.Application(client_max_size=1 << 26, middlewares=[guard])
    application.add_routes(routes)
    return application


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m freevideo_engine.engine_worker')
    parser.add_argument('--base', required=True)
    parser.add_argument('--models')
    parser.add_argument('--port', type=int, required=True)
    args = parser.parse_args(argv)
    from .comfy_environment import executor_device
    device = executor_device()
    if not device or os.environ.get('CUDA_VISIBLE_DEVICES') != device:
        raise SystemExit('The card this worker runs on is not set')
    token = os.environ.pop(TOKEN_ENV, '')
    if not token:
        raise SystemExit('No token')
    from . import host
    from types import SimpleNamespace
    # Generation reads its folders and arguments through the host, as on the page service; nothing is served here
    # but the routes above (no pages, no task service, no cleanup: those are the page service's).
    host.install(SimpleNamespace(args=SimpleNamespace(listen='127.0.0.1', port=args.port, disable_metadata=False),
                                 send_sync=None, routes=web.RouteTableDef(), prompt_queue=None),
                 host.Folders(args.base, args.models))
    # The page service keeps the report index (report-ids.json): one writer, not one per card.
    from .comfy_progress import REPORTS
    REPORTS._remember = lambda token, output: None
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    web.run_app(app(Worker(device, token)), host='127.0.0.1', port=args.port, print=None, access_log=None)


if __name__ == '__main__':
    main()
