"""Routes for script cards and episodes, beside the canvas routes (canvas_routes.py) on the same server.

    POST /freevideo/canvas/v1/canvases/{id}/breakdown         {card, key, continue?}  -> {state, ...}
    GET  /freevideo/canvas/v1/canvases/{id}/breakdown?card=    -> the breakdown's state, and kept/replaced counts
    POST /freevideo/canvas/v1/canvases/{id}/breakdown/cancel  {card}
    POST /freevideo/canvas/v1/canvases/{id}/next-episode      {key}                   -> {id, episode, revision}

A pasted shot table is put on the canvas before the answer. Any other script is asked of the local model, part by
part, on a thread. While it runs the canvas socket carries {type: 'breakdown', card, state: 'running', done, total,
found} with the rows each part found, which the page shows as rows still on their way. The rows land on the canvas
once, as one ordinary change (type 'ops') that one undo takes back: when every part is done, when the breakdown is
cancelled (the parts done so far), or when a part does not finish (the parts before it; the script card remembers
how far it came, so {continue: true} breaks the rest into shots and adds them).
"""
from __future__ import annotations

import logging
import secrets
import threading
import time

from . import canvas_origin, canvas_script as scripts

log = logging.getLogger(__name__)
PREFIX = '/freevideo/canvas/v1'
APPLY_TRIES = 4
CAST_ROWS = 1_000_000       # every one of the library: a name not read would be said not to be there
KEEP_ANSWERS = 1000   # answers kept for requests sent again

# Why a breakdown stopped, as a code the page words in the user's language.
FAILED_NO_SHOTS = 'no_shots'          # the model answered, but this part became no shots
FAILED_MODEL = 'model_unavailable'    # no answer at all (the model is not installed or could not run)
FAILED_EMPTY = 'empty_script'
FAILED_CHANGED = 'canvas_changed'     # the script card was removed, or the canvas kept changing under the write
FAILED_ERROR = 'error'


class BreakdownError(Exception):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.code, self.status = code, status


def _why(problem):
    return FAILED_NO_SHOTS if problem is not None and problem.code == 'plan_failed' else FAILED_MODEL


class Breakdowns:
    """One breakdown at a time per script card. `store` is the CanvasStore, `publish(canvas, message)` the socket,
    `ask_for(canvas, stop)` the local model's ask, `has_model()` whether that model is installed now, `cast_rows()`
    the cast library rows."""

    def __init__(self, store, publish, *, ask_for=None, has_model=lambda: True, cast_rows=lambda: [], clock=time.time):
        self.store, self.publish, self.ask_for, self.cast_rows, self.clock = store, publish, ask_for, cast_rows, clock
        self.has_model = has_model
        self.lock = threading.Lock()
        self.episode_lock = threading.Lock()  # one new episode at a time, so two never take the same number
        self.running = {}   # (canvas, card) -> state (with the private _stop event)
        self.finished = {}  # (canvas, card) -> the last breakdown's final state
        self.answers = {}   # (canvas, card, key) -> answer, so a request sent again changes nothing
        self.episodes = {}  # (canvas, key) -> answer of next_episode

    @staticmethod
    def _remember(answers, key, value):
        answers[key] = value
        while len(answers) > KEEP_ANSWERS:
            answers.pop(next(iter(answers)))

    @staticmethod
    def _public(value):
        return {k: v for k, v in value.items() if not k.startswith('_')}

    def _script(self, canvas, card):
        found = self.store.get(canvas)
        script = scripts._cards(found['document']).get(card)
        if script is None or script.get('type') != 'script':
            raise BreakdownError('not_a_script')
        return found, script

    def state(self, canvas, card):
        """The running or last breakdown, plus what a new breakdown would keep and replace (for its confirmation)."""
        found, _script = self._script(canvas, card)
        kept, replaced = scripts.breakdown_counts(found['document'], card)
        with self.lock:
            value = self.running.get((canvas, card)) or self.finished.get((canvas, card))
            value = self._public(value) if value else dict(state='none')
        return dict(value, kept=kept, replaced=replaced)

    # Writing ---------------------------------------------------------------------------------------------------
    def _apply(self, canvas, card, rows, key, by, *, append=False, parts=None, device=False):
        """Put the rows on the canvas as it is now; a change that landed in between is read and built on. device: another
        device wrote the script, so what is made from it is that device's words too, whoever asked for it."""
        library = {r['id']: r for r in self.cast_rows() if isinstance(r, dict) and r.get('id')}
        names = list(dict.fromkeys(n for row in rows for n in row.get('cast') or []))
        matches = scripts.match_names(names, list(library.values()))
        unknown = [n for n, m in matches.items() if not m]
        for _ in range(APPLY_TRIES):
            found, _script = self._script(canvas, card)
            ops = scripts.breakdown_ops(found['document'], card, rows, matches, now=self.clock(), cast_cards=library,
                                        append=append, parts=parts)
            try:
                wrote = canvas_origin.DEVICE.set(device)
                try:
                    result = self.store.apply(canvas, found['revision'], key, ops, by=by)
                finally:
                    canvas_origin.DEVICE.reset(wrote)
            except Exception as error:
                code = getattr(error, 'code', None)
                if code == 'stale_revision':
                    continue
                if code == 'idempotency_conflict':
                    # The key was used for another change: a page makes a new key for every request.
                    raise BreakdownError('key_used', 409) from None
                raise
            if not result.get('replayed'):
                self.publish(canvas, dict(type='ops', revision=result['revision'], key=result['key'], by=result.get('by'),
                                          kind='change', ops=ops, patches=result.get('patches')))
            return result['revision'], unknown
        raise BreakdownError(FAILED_CHANGED, 409)

    def start(self, canvas, card, key, *, by='page', resume=False):
        with self.lock:
            if (canvas, card, key) in self.answers:
                return dict(self.answers[(canvas, card, key)])
            if (canvas, card) in self.running:
                return self._public(self.running[(canvas, card)])
        found, script = self._script(canvas, card)
        text = script.get('text') or ''
        if not text.strip():
            raise BreakdownError(FAILED_EMPTY)
        device = self.store.from_devices(script)
        table = None if resume else scripts.parse_table(text)
        if table is not None:
            revision, unknown = self._apply(canvas, card, table, key, by, device=device)
            self._english_later(canvas, table, script)
            value = dict(state='done', rows=len(table), unknown=unknown, revision=revision, source='table')
            with self.lock:
                self.finished[(canvas, card)] = value
                self._remember(self.answers, (canvas, card, key), value)
            return dict(value)
        if self.ask_for is None or not self.has_model():
            raise BreakdownError(FAILED_MODEL, 503)
        skip, met = 0, ()
        if resume:
            meta = scripts.script_settings(script)
            # Only the same script continues where it stopped; a script changed since starts again.
            if meta.get('source') == scripts.digest(text) and isinstance(meta.get('parts_done'), int):
                skip = meta['parts_done']
                met = scripts.table_names(found['document'], card)
            else:
                resume = False
        total = len(scripts.split_parts(text))
        stop = threading.Event()
        with self.lock:
            if (canvas, card) in self.running:
                return self._public(self.running[(canvas, card)])
            value = self.running[(canvas, card)] = dict(state='running', done=skip, total=total, source='model', _stop=stop)
        threading.Thread(target=self._run, args=(canvas, card, text, key, by, stop, skip, met, resume, script, device), daemon=True,
                         name='breakdown-' + card).start()
        return self._public(value)

    def _english_later(self, canvas, rows, script, people=None):
        """A breakdown's rows (a table written by hand, or the model's): their prompt texts put into English once they
        are on the canvas (prompt_english), when the local model is there; nothing waits for it, so the breakdown takes
        no longer for it. A shot generated before it is done has its prompt as written."""
        style = scripts.script_settings(script).get('style')
        names = [n for n in (people or {}) if not scripts.is_voice(n)]
        texts = scripts.prompt_texts(rows, people, names) + ([style] if isinstance(style, str) and style.strip() else [])
        if not texts or self.ask_for is None or not self.has_model():
            return
        from .prompt_english import expect
        expect(texts)   # now, so a shot generated before the thread asks waits for these

        def run():
            try:
                from .prompt_english import translate
                said = [l['who'] for row in rows for l in row.get('lines') or [] if l.get('who')]
                translate(texts, self.ask_for(canvas, lambda: False), names=list(dict.fromkeys(names + said)),
                          about={n: (p or {}).get('look') for n, p in (people or {}).items()})
            except Exception:
                log.debug('[FreeVideo] No English for the prompt of this table', exc_info=True)
            finally:
                # Whatever stopped it (ask_for failing before translate asks anything included), no run waits for
                # these any longer; those without English are counted as failed.
                from .prompt_english import memory, settled
                settled(texts, failed=[t for t in texts if memory().get(t.strip()) is None])
        threading.Thread(target=run, daemon=True, name='english-' + canvas).start()

    def _tell(self, canvas, card, value):
        self.publish(canvas, dict(type='breakdown', card=card, **self._public(value)))

    def _run(self, canvas, card, text, key, by, stop, skip, met, resume, script=None, device=False):
        value = self.running[(canvas, card)]
        placed = None

        def progress(done, total, rows):
            value.update(done=done, total=total)
            self._tell(canvas, card, dict(value, found=rows))

        try:
            ask = self.ask_for(canvas, stop.is_set)
            rows, people, problem = scripts.plan_parts(text, ask, progress=progress, stop=stop.is_set, skip=skip, met=met,
                                                       english=False)
            stopped = stop.is_set() or getattr(problem, 'code', None) == 'stopped'
            done, total = value['done'], value['total']
            if not rows:
                final = dict(state='cancelled') if stopped else dict(state='failed', error=_why(problem), done=done, total=total)
            else:
                unfinished = done < total
                revision, unknown = self._apply(canvas, card, rows, key, by, append=resume,
                                                parts=(done, total) if unfinished else None, device=device)
                final = dict(state='cancelled' if stopped else 'done', rows=len(rows), unknown=unknown, revision=revision,
                             source='model', done=done, total=total,
                             # How the script describes the people the library does not know: the new card's description.
                             looks={n: people[n]['look'] for n in unknown if people.get(n, {}).get('look')})
                if unfinished and not stopped:
                    final.update(partial=True, error=_why(problem))
                placed = rows, people
        except BreakdownError as error:
            final = dict(state='failed', error=error.code)
        except Exception:
            log.warning('[FreeVideo] Script breakdown failed', exc_info=True)
            final = dict(state='failed', error=FAILED_ERROR)
        with self.lock:
            self.running.pop((canvas, card), None)
            self.finished[(canvas, card)] = final
            if final['state'] == 'done':
                self._remember(self.answers, (canvas, card, key), final)
        self._tell(canvas, card, final)
        if placed is not None:
            self._english_later(canvas, placed[0], script or {}, placed[1])

    def cancel(self, canvas, card):
        """Stop after the part being asked; the parts done so far land on the canvas."""
        with self.lock:
            value = self.running.get((canvas, card))
        if value is None:
            return self.state(canvas, card)
        value['_stop'].set()
        return dict(state='cancelling')

    def next_episode(self, canvas, key):
        with self.lock:
            if (canvas, key) in self.episodes:
                return dict(self.episodes[(canvas, key)])
        with self.episode_lock:
            return self._next_episode(canvas, key)

    def _next_episode(self, canvas, key):
        with self.lock:
            if (canvas, key) in self.episodes:
                return dict(self.episodes[(canvas, key)])
        found = self.store.get(canvas)
        project, episode = found.get('project'), found.get('episode')
        if not project:
            # A canvas made on its own becomes the first episode of a project of its own.
            project, episode = 'p' + secrets.token_hex(8), episode or 'e01'
            self.store.set_place(canvas, project=project, episode=episode)
        taken = {row.get('episode') for row in self.store.list(project)}
        following = scripts.next_episode(episode, taken)
        created = self.store.create(project=project, episode=following, title=None,
                                    document=scripts.episode_document(found['document']), copied=True)
        value = dict(id=created['id'], revision=created['revision'], project=project, episode=following)
        with self.lock:
            self._remember(self.episodes, (canvas, key), value)
        return dict(value)


def job_ask(server):
    """The local model's ask on this process's job queue, as the built-in director's films use it. The queue is
    read when a breakdown starts: the agent routes that make it register after the canvas routes."""
    from .agent import builtin_director
    from .agent.productions import _JobTools
    closed = threading.Event()

    def ask_for(canvas, stop):
        return builtin_director.JobAsk(_JobTools(server._freevideo_agent, 'canvas:' + canvas, stop, closed), stop=stop)
    return ask_for


def model_installed(server):
    """Whether the local model the built-in director asks (the prompt model in Settings) is installed and the job
    queue is running."""
    try:
        if getattr(server, '_freevideo_agent', None) is None:
            return False
        service = getattr(server, '_freevideo_prompt_vlm', None)
        if service is None:
            return False
        from .prompt_vlm import assets
        root, _machine = service.installation()
        return bool(assets.ready(root))
    except Exception:
        return False


def writer(request):
    """Who a page's change is by, as canvas_routes names it: 'server' and 'agent:...' are FreeVideo's own writers,
    which a page cannot claim."""
    client = request.headers.get('X-FreeVideo-Client', '')[:80]
    return client if client and client != 'server' and not client.startswith(('agent:', 'assistant')) else 'page'


def register(server=None):
    """Add the routes to the canvas routes' server, with their guard (access, write header, errors) and reply.

    Called after canvas_routes.register; does nothing when the canvas routes are off."""
    import asyncio
    if server is None:
        from . import host
        server = host.server()
    canvases = getattr(server, '_freevideo_canvas', None)
    if canvases is None or getattr(server, '_freevideo_canvas_script', None) is not None:
        return getattr(server, '_freevideo_canvas_script', None)
    routes, guarded, reply = canvases.routes, canvases.guarded, canvases.reply

    def cast_rows():
        jobs = getattr(server, '_freevideo_agent', None)
        return jobs.cast.list(limit=CAST_ROWS)['cards'] if jobs is not None else []
    breakdowns = server._freevideo_canvas_script = Breakdowns(
        canvases.store, canvases.publish, ask_for=job_ask(server), has_model=lambda: model_installed(server),
        cast_rows=cast_rows)
    # The English of breakdowns' prompt texts is kept beside the settings (prompt_english), so it outlives the engine.
    try:
        from .comfy_bridge import installation_root
        from .prompt_english import keep_in
        keep_in(installation_root())
    except Exception:
        log.debug('[FreeVideo] The prompt English is kept in memory only', exc_info=True)

    def answer(work):
        async def handler(request, body):
            try:
                return reply(await asyncio.to_thread(work, request, body or {}))
            except BreakdownError as error:
                return reply(dict(error=error.code), error.status)
        return handler

    def identity(value):
        if not isinstance(value, str) or not scripts.ID.match(value):
            raise BreakdownError('invalid')
        return value

    def key(body):
        value = body.get('key')
        if not isinstance(value, str) or not scripts.KEY.match(value):
            raise BreakdownError('invalid')
        return value

    by = getattr(canvases, 'by', None) or writer

    def start(request, body):
        return breakdowns.start(request.match_info['id'], identity(body.get('card')), key(body), by=by(request),
                                resume=body.get('continue') is True)

    routes.post(PREFIX + '/canvases/{id}/breakdown')(guarded(True)(answer(start)))
    routes.get(PREFIX + '/canvases/{id}/breakdown')(guarded(False)(answer(
        lambda request, body: breakdowns.state(request.match_info['id'], identity(request.query.get('card'))))))
    routes.post(PREFIX + '/canvases/{id}/breakdown/cancel')(guarded(True)(answer(
        lambda request, body: breakdowns.cancel(request.match_info['id'], identity(body.get('card'))))))
    routes.post(PREFIX + '/canvases/{id}/next-episode')(guarded(True)(answer(
        lambda request, body: breakdowns.next_episode(request.match_info['id'], key(body)))))
    from . import old_looks
    old_looks.register(server)      # what a prompt still says of a character that was changed for another
    return breakdowns
