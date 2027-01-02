"""Text read aloud for a sound card of the canvas.

The editing page reads one text at a time and is told when something else is at work. A canvas asks for many things at
once, so here a reading waits its turn: behind a video, a picture, music or the editing page's own reading, first come first
served, without a limit on how many wait. The reading itself is dubbing/service.py's; what it made is copied to the output
folder, where the page takes it for the card.

The words, the names of files and the voice are never logged and never part of an answer.
"""
import logging
import math
import re
import secrets
import shutil
import threading
import time
from collections import deque
from pathlib import Path

from . import known_reasons
from .keep_awake import awake_for

FOLDER = 'freevideo-speech'
KEPT = 50       # finished readings the page can still ask about; those that wait are never counted
POLL_SECONDS = .5
MAX_CARD = 256
_JOB_ID = re.compile(r's-[0-9a-f]{32}')
_FIELDS = {'card', 'text', 'voice', 'tone', 'speed', 'seed', 'download'}
ACTIVE = ('queued', 'running')
# What the reading service says of a failure -> what the page words. Anything else is 'speech_failed'.
REASONS = {'reference_short': 'voice_short', 'no_voice': 'no_voice', 'unsupported_media': 'voice_unreadable', 'disk_space': 'disk_space',
           'download_failed': 'download_failed', 'not_published': 'unsupported', 'unsupported': 'unsupported', 'timeout': 'timeout',
           'model_missing': 'models_missing', 'out_of_memory': 'out_of_memory'}


class SpeechRefused(Exception):
    """A request that cannot be taken, with the reason the page words and the HTTP status."""
    def __init__(self, code, status=400, **fields):
        super().__init__(code)
        self.code, self.status, self.fields = code, status, fields


class SpeechFailed(Exception):
    def __init__(self, code, exception=None, short=None):
        super().__init__(code)
        self.code, self.exception, self.short = code, exception, short


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def validate(body):
    """The page's request -> what is read, before the voice is looked up. Unknown fields and a voice given in two ways are refused."""
    from .dubbing import service, speech
    if not isinstance(body, dict) or set(body) - _FIELDS:
        raise SpeechRefused('invalid_request')
    card, text, voice = body.get('card'), body.get('text'), body.get('voice')
    seed, download = body.get('seed'), body.get('download', False)
    tone, speed = body.get('tone', ''), body.get('speed', 1.)
    if (not isinstance(card, str) or not 0 < len(card) <= MAX_CARD or not isinstance(text, str)
            or '\x00' in text or not isinstance(tone, str) or '\x00' in tone or not service.readable(text, tone, speed) or type(download) is not bool or not isinstance(voice, dict)
            or seed is not None and (type(seed) is not int or not 0 <= seed < 2**31)):
        raise SpeechRefused('invalid_request')
    if not speech.sentences(text):
        raise SpeechRefused('no_text')
    kinds = {'own': {'own'}, 'cast': {'cast'}, 'file': {'file', 'start', 'end'}}
    kind = next((name for name in kinds if name in voice), None)
    if kind is None or set(voice) - kinds[kind] or not isinstance(voice[kind], str) or not voice[kind]:
        raise SpeechRefused('invalid_request')
    start, end = voice.get('start', 0.), voice.get('end')
    if not _number(start) or start < 0 or end is not None and (not _number(end) or end <= start):
        raise SpeechRefused('invalid_request')
    return dict(card=card, text=text, voice=dict(voice), tone=tone.strip(), speed=float(speed), seed=secrets.randbelow(2**31) if seed is None else seed, download=download)


def _seconds(path):
    """How long the sound of a file is; None where the file does not say."""
    import av
    with av.open(str(path)) as container:
        stream = container.streams.audio[0]
        if stream.duration is not None and stream.time_base:
            return float(stream.duration * stream.time_base)
        return None if container.duration is None else container.duration / 1e6


class SpeechQueue:
    """One worker, first in first out, cancellable. `service`: a callable giving the reading service, or None where there is none."""
    def __init__(self, root, *, service, cast=None, video_busy=None, seconds=_seconds, poll=POLL_SECONDS):
        self.root = Path(root).absolute()
        self.service, self.cast, self.seconds, self.poll = service, cast, seconds, poll
        self.video_busy = video_busy or (lambda: False)
        self.lock = threading.RLock()
        self.jobs = {}
        self.pending = deque()
        self.worker = None

    # What is asked for ------------------------------------------------------------------------------------
    def _voice(self, voice):
        """{file[, start, end]} of the recording whose voice reads: an absolute path, never one the page gave."""
        if 'own' in voice:
            from .dubbing import voice_list
            path = voice_list.path(voice['own'])
            if path is None:
                raise SpeechRefused('voice_missing', 409)
            return dict(file=str(path))
        if 'cast' in voice:
            from .canvas_objects import cast_voice
            try:
                card = self.cast(voice['cast']) if self.cast is not None else None
            except Exception:  # noqa: BLE001 - the library's own errors for a card that is gone or cannot be read
                card = None
            if card is None:
                raise SpeechRefused('voice_missing', 409)
            clip = cast_voice(card)
            if not clip:
                raise SpeechRefused('no_voice', 409)
            return dict(file=self._resolved(clip, 409))
        path = self._resolved(voice['file'], 400)
        span = {name: float(voice[name]) for name in ('start', 'end') if voice.get(name) is not None}
        if span:
            try:
                long = self.seconds(path)
            except Exception:  # noqa: BLE001 - whatever the reader makes of a damaged file
                raise SpeechRefused('voice_unreadable', 409) from None
            # The page rounds what it shows: a hair past the end is the end.
            if long is not None and (span.get('start', 0.) >= long or span.get('end', 0.) > long + .05):
                raise SpeechRefused('invalid_request')
        return dict(file=path, **span)

    def _resolved(self, name, status):
        try:
            return str(self.service().resolve(name))
        except (ValueError, OSError, IndexError, KeyError):
            raise SpeechRefused('voice_missing' if status == 409 else 'invalid_request', status) from None

    def model(self):
        """{available, ready, bytes} of what reads a text aloud on this computer; not there while its plugin is switched off."""
        service = self.service()
        if service is None:
            return dict(available=False, ready=False, bytes=0)
        state = service.info(True)
        ready = bool(state.get('ready'))
        return dict(available=not state.get('voice_off') and (ready or bool(state.get('published') and state.get('supported'))), ready=ready, bytes=int(state.get('bytes') or 0))

    def submit(self, body):
        request = validate(body)
        with self.lock:
            waiting = self._of(request['card'])
            if waiting is not None:
                return self._view(waiting)
        model = self.model()
        if not model['available']:
            raise SpeechRefused('unsupported', 409)
        voice = self._voice(request.pop('voice'))
        if not model['ready'] and not request['download']:
            raise SpeechRefused('models_missing', 409, bytes=model['bytes'])
        identity = 's-' + secrets.token_hex(16)
        job = dict(id=identity, card=request['card'], state='queued', phase='waiting', fraction=0., reason=None, result=None,
                   request=dict(request, voice=voice), stop=threading.Event())
        with self.lock:
            # Two presses a moment apart: the one that came first is the card's.
            waiting = self._of(request['card'])
            if waiting is not None:
                return self._view(waiting)
            done = [key for key, row in self.jobs.items() if row['state'] not in ACTIVE]
            for old in done[:max(0, len(done) - KEPT + 1)]:
                del self.jobs[old]
            self.jobs[identity] = job
            self.pending.append(identity)
            if self.worker is None or not self.worker.is_alive():
                self.worker = threading.Thread(target=awake_for('dubbing', self._run), name='freevideo-canvas-speech', daemon=True)
                try:
                    self.worker.start()
                except (RuntimeError, MemoryError):
                    # The system has no room for a thread just now: refused, and the next press tries again.
                    self.worker = None
                    self.pending.remove(identity)
                    del self.jobs[identity]
                    raise SpeechRefused('out_of_memory', 503) from None
            return self._view(job)

    def _of(self, card):
        """The card's reading that waits or goes on. One that is being stopped is not: what is asked for after a stop is read."""
        return next((job for job in self.jobs.values() if job['card'] == card and job['state'] in ACTIVE and not job['stop'].is_set()), None)

    @staticmethod
    def _over(job):
        """The words are kept no longer than they are needed."""
        job['request'] = dict(seed=job['request']['seed'])

    def _view(self, job):
        value = {key: job[key] for key in ('id', 'state', 'phase', 'fraction', 'reason', 'result')}
        if job['state'] == 'failed':
            value.update({key: job[key] for key in ('log_mark', 'exception', 'short') if job.get(key) is not None})
        return value

    def get(self, identity):
        if not isinstance(identity, str) or not _JOB_ID.fullmatch(identity):
            raise SpeechRefused('invalid_request')
        with self.lock:
            if identity not in self.jobs:
                raise SpeechRefused('missing', 404)
            return self._view(self.jobs[identity])

    def cancel(self, identity):
        with self.lock:
            self.get(identity)
            job = self.jobs[identity]
            if job['state'] in ACTIVE:
                job['stop'].set()
                if identity in self.pending:
                    self.pending.remove(identity)
                    job.update(state='cancelled', phase=None)
                    self._over(job)
            return self._view(job)

    # The work ---------------------------------------------------------------------------------------------
    def _phase(self, job, name, fraction=0.):
        with self.lock:
            job.update(phase=name, fraction=max(0., min(.99, float(fraction))))

    def _done_by(self, job, service, action, value, report):
        """One piece of the reading service's work, begun once nothing stands before it; its last state."""
        while True:
            while True:
                if job['stop'].is_set():
                    raise InterruptedError('cancelled')
                if not service.busy() and not service.wanted() and (action == 'install' or not self.video_busy()):
                    break
                self._phase(job, 'waiting')
                job['stop'].wait(self.poll)
            try:
                key = service.start(action, value, trusted=True)['job']
            except ValueError as error:
                if str(error) == 'busy':        # the editing page was a moment earlier
                    continue
                raise SpeechFailed(REASONS.get(str(error), 'speech_failed')) from error
            stopped = False
            while True:
                try:
                    state = service.status(key)
                except ValueError:
                    raise SpeechFailed('speech_failed') from None
                if state.get('phase') in ('complete', 'failed', 'cancelled'):
                    break
                if job['stop'].is_set() and not stopped:
                    stopped = True
                    service.cancel(key)
                report(state)
                time.sleep(self.poll)
            if job['stop'].is_set() or stopped:
                raise InterruptedError('cancelled')
            if state['phase'] == 'complete':
                return state
            if state.get('error') == 'busy':        # the card was taken as it began
                continue
            if state['phase'] == 'cancelled':
                raise InterruptedError('cancelled')
            raise SpeechFailed(REASONS.get(state.get('error'), 'speech_failed'), state.get('exception'), state.get('short'))

    def _read(self, job):
        service, request = self.service(), job['request']
        if service is None:
            raise SpeechFailed('unsupported')
        if request['download'] and not self.model()['ready']:
            def fetched(state):
                total = state.get('total') or 0
                self._phase(job, 'downloading', max(job['fraction'] if job['phase'] == 'downloading' else 0., (state.get('done') or 0) / total if total else 0.))
            self._done_by(job, service, 'install', dict(accept_download=True), fetched)

        def said(state):
            if state.get('phase') == 'starting':        # a picture or music at work is waited for inside the service
                self._phase(job, 'waiting')
            elif state.get('phase') == 'synthesizing':
                self._phase(job, 'reading', (state.get('index') or 0) / (state.get('count') or 1))
            elif state.get('phase') != 'finishing':
                self._phase(job, 'preparing')
        state = self._done_by(job, service, 'read', dict(read=dict(text=request['text'], tone=request['tone'], speed=request['speed']), reference=request['voice'], seed=request['seed']), said)
        name = next((row['file'] for row in state.get('lines') or () if row.get('file')), None)
        if name is None:
            raise SpeechFailed('speech_failed')
        return service.resolve(name)

    def _keep(self, made, identity):
        """What was read, in the output folder under its last name only once all of it is there."""
        from . import shared_file
        relative = '%s/%s%s' % (FOLDER, identity[2:], Path(made).suffix.lower() or '.wav')
        out = self.root / relative
        part = out.with_name('.' + out.name + '.part')
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copyfile(made, part)
            shared_file.replace(part, out)
        except BaseException:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return 'generated:' + relative, out

    def _run(self):
        while True:
            with self.lock:
                if not self.pending:
                    self.worker = None
                    return
                job = self.jobs[self.pending.popleft()]
                job['state'] = 'running'
            try:
                source, out = self._keep(self._read(job), job['id'])
                try:
                    seconds = self.seconds(out)
                except Exception:  # noqa: BLE001 - the page reads the length itself then
                    seconds = None
                with self.lock:
                    job.update(state='done', phase=None, fraction=1., result=dict(
                        source=source, seconds=None if seconds is None else round(seconds, 3), seed=job['request']['seed']))
            except BaseException as error:  # noqa: BLE001 - every outcome is the job's; the worker keeps serving
                with self.lock:
                    if isinstance(error, InterruptedError) or job['stop'].is_set():
                        job.update(state='cancelled', phase=None, reason=None)
                    else:
                        from . import engine_log
                        from .disk_space import ran_out
                        code = error.code if isinstance(error, SpeechFailed) else 'disk_space' if ran_out(error) else 'speech_failed'
                        if not isinstance(error, SpeechFailed):
                            # Its name alone: the message of a failed copy holds paths.
                            logging.warning('[FreeVideo] Reading a text aloud for a canvas failed: %s', type(error).__name__)
                        job.update(state='failed', phase=None, reason=code, short=getattr(error, 'short', None), log_mark=engine_log.mark(),
                                   exception=getattr(error, 'exception', None) or known_reasons.exception_name(error))
                if not isinstance(error, Exception):
                    raise
            finally:
                self._over(job)


def register(server=None):
    """Add the routes beside the canvas's own, with their guard and reply; nothing where the canvas routes are off."""
    import asyncio
    if server is None:
        from . import host
        server = host.server()
    canvases = getattr(server, '_freevideo_canvas', None)
    if canvases is None or getattr(server, '_freevideo_canvas_speech', None) is not None:
        return getattr(server, '_freevideo_canvas_speech', None)
    from .canvas_routes import PREFIX
    from .editor_export import _output_root
    from .steward import STEWARD

    def cast(identity):
        jobs = getattr(server, '_freevideo_agent', None)
        return jobs.cast.get(identity) if jobs is not None else None
    queue = server._freevideo_canvas_speech = SpeechQueue(
        _output_root(), service=lambda: getattr(server, '_freevideo_dubbing', None), cast=cast, video_busy=lambda: STEWARD.video_busy(server))
    routes, guarded, reply = canvases.routes, canvases.guarded, canvases.reply

    def answer(work):
        async def handler(request, body):
            try:
                return reply(await asyncio.to_thread(work, request, body))
            except SpeechRefused as error:
                return reply(dict(error.fields, reason=error.code), error.status)
        return handler

    def stopped(request, body):
        if set(body) != {'id'}:
            raise SpeechRefused('invalid_request')
        return dict(job=queue.cancel(body['id']))

    routes.post(PREFIX + '/speech')(guarded(True)(answer(lambda request, body: dict(job=queue.submit(body)))))
    routes.get(PREFIX + '/speech')(guarded(False)(answer(
        lambda request, body: dict(job=queue.get(request.query['id'])) if 'id' in request.query else queue.model())))
    routes.post(PREFIX + '/speech/cancel')(guarded(True)(answer(stopped)))
    return queue
