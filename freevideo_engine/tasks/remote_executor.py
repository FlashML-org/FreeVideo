"""RemoteExecutor: runs a generation task on a FreeVideo server through its gateway (Remote API v1).

Implements the job store's executor interface (tasks/executor.py) for a server reached over the encrypted
channel. Standard library only and nothing from freevideo_engine, so the light client can carry this file as
it is; the channel is given by the caller (the remote client's Session, or a stand-in in tests) and needs:

    request(method, params, timeout=None) -> result dict    (raises an error with .code on a refusal)
    on_push(callback)        callback(message) for {'v': 1, 'push': 'events' | 'status', 'data': {...}}
    upload(path, name, progress=None) -> {'asset': id}
    fetch(job, offset, out_path, progress=None) -> {'size', 'sha256', ...}
    closed                   True once the connection is gone (then runs read as unreachable)

The job store reads state, history, result, progress and position while it holds its lock, so they only read
this executor's cache, filled by pushed events. Uploads, the result download, cancel and the ack run on this
executor's own threads.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
import uuid

TERMINAL = ('succeeded', 'failed', 'cancelled', 'interrupted')
WAITING = ('waiting', 'queued')
RUNNING = ('running', 'cancelling')
# The fixed terminal error codes of the gateway (mapping.md, G3); anything else is unknown.
CODES = {'generation_failed': True, 'out_of_memory': True, 'insufficient_memory': False, 'interrupted': True,
         'cancelled': False, 'server_restarted': False, 'expired': False, 'invalid_media': False, 'not_ready': True}
# Refusals that mean the server has already cleared the run: nothing more will come of it.
CLEARED = {'server_restarted': 'server_restarted', 'expired': 'expired', 'not_found': 'expired'}
MESSAGES = {'server_restarted': 'The server restarted and cleared this run before the result was fetched.',
            'expired': 'The server keeps results for a limited time and cleared this one before it was fetched.',
            'checksum': 'The video fetched from the server was incomplete or damaged, so it was not saved.'}


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as source:
        for chunk in iter(lambda: source.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


# A server's job id names a file here (<downloads>/<job>.mp4), so only plain names are taken from it.
JOB_ID = re.compile(r'[A-Za-z0-9_-]{1,64}')


def remote_spec(spec):
    """The request the server gets: the task's own fields, minus what only this computer understands."""
    return {key: value for key, value in spec.items() if key not in ('depends_on', 'request')}


class RemoteExecutor:
    local_gpu = False

    def __init__(self, session, downloads, *, place=None, kept=None, name='remote', start_thread=None,
                 sleep=time.sleep, attempts=None):
        """downloads: folder for fetched results. place(job) -> (path, relative): where a result is kept and
        the name the job store's library knows it by (default: <downloads>/<job>.mp4, 'remote/<job>.mp4').
        kept(job, path, event): called once a checked result is in place (the caller files it in its library)."""
        self.kept = kept
        self.session, self.name = session, name
        self.downloads = Path(downloads)
        # A caller's place files results where its library keeps them; the default one keeps them in downloads, and a
        # result it names is refused unless it is inside that folder.
        self.own_place = place is None
        self.place = place or (lambda job: (self.downloads / ('%s.mp4' % job), 'remote/%s.mp4' % job))
        # The jobs this computer submitted (or a job store row names after a restart): the only ones whose events
        # are followed and whose results are fetched. A server pushing any other job is ignored.
        self.tracked = set()
        self.start_thread = start_thread or (lambda work: threading.Thread(target=work, daemon=True).start())
        self.lock = threading.Lock()
        self.runs = {}            # job -> dict(event, fetched, sha256, fetch_error, fetching)
        self.status = {}
        # attempts=None: an owed acknowledgement is retried (with growing pauses) until the server has it.
        self.sleep, self.attempts = sleep, attempts
        # Acknowledgements owed to the server: written here before release returns, sent from this executor's
        # thread, and sent again by the next executor after a restart. One JSON line per change; rewritten at
        # start with only what is still owed.
        self.pending_path = self.downloads / 'pending-acks.jsonl'
        # Results checked and put in place, by job: a release after a restart (empty cache) still knows the sha256
        # to acknowledge. Kept apart from the pending list, so nothing is acknowledged before the job store keeps it.
        self.fetched_path = self.downloads / 'fetched.jsonl'
        self.pending_lock = threading.Lock()
        self.acking = set()
        session.on_push(self._push)
        self._compact()
        self._send_owed()

    # Pushed events --------------------------------------------------------------------------------------
    def _push(self, message):
        if not isinstance(message, dict):
            return
        data = message.get('data') if isinstance(message.get('data'), dict) else {}
        if message.get('push') == 'status':
            with self.lock:
                self.status = data
            return
        job = data.get('job')
        if message.get('push') != 'events' or not self._known(job):
            return
        with self.lock:
            run = self.runs.setdefault(job, {})
            run['event'] = data
            fetch = data.get('status') == 'succeeded' and not run.get('fetched') and not run.get('fetching')
            if fetch:
                run['fetching'] = True
        if fetch:
            self.start_thread(lambda: self._fetch(job))

    def _known(self, job):
        """Whether a job id from the server is one this computer follows (and a plain name)."""
        if not isinstance(job, str) or not JOB_ID.fullmatch(job):
            return False
        with self.lock:
            return job in self.tracked

    def _track(self, job):
        if not isinstance(job, str) or not JOB_ID.fullmatch(job):
            raise ValueError('The server named the run with an id this computer does not take')
        with self.lock:
            self.tracked.add(job)

    def _inside(self, path):
        """The result's place, only when it is inside the downloads folder."""
        folder = self.downloads.resolve()
        resolved = Path(path).resolve()
        if resolved.parent != folder and folder not in resolved.parents:
            raise ValueError('A result would be kept outside the downloads folder')
        return Path(path)

    def _fetch(self, job):
        """Download the result (resuming a partial file), check it against the server's sha256, keep it."""
        try:
            if not self._known(job):
                raise ValueError('untracked')
            path = self.place(job)[0]
            path = self._inside(path) if self.own_place else Path(path)
        except ValueError:
            with self.lock:
                self.runs.setdefault(job, {}).update(fetching=False, fetch_error='unknown')
            return
        part = Path(str(path) + '.partial')
        try:
            part.parent.mkdir(parents=True, exist_ok=True)
            offset = part.stat().st_size if part.exists() else 0
            answer = self.session.fetch(job, offset, str(part))
            if sha256_file(part) != answer.get('sha256'):
                part.unlink()
                raise ValueError('checksum')
            os.replace(part, path)
            self._note(dict(job=job, sha256=answer['sha256']), self.fetched_path)
            if self.kept is not None:
                with self.lock:
                    event = dict(self.runs[job].get('event') or {})
                self.kept(job, path, event)
            with self.lock:
                self.runs[job].update(fetched=str(path), sha256=answer['sha256'], fetching=False)
        except Exception as error:
            code = getattr(error, 'code', None)
            if code == 'unreachable' or getattr(self.session, 'closed', False):
                # The connection dropped: not a failure. The partial file stays and the next look at the run,
                # once connected again, continues the download from it (plan-070 acceptance 9).
                with self.lock:
                    self.runs[job].update(fetching=False)
                return
            with self.lock:
                self.runs[job].update(fetching=False, fetch_error=CLEARED.get(code) or (code if code in CODES else
                                      'checksum' if str(error) == 'checksum' else 'unknown'))

    # Starting -------------------------------------------------------------------------------------------
    async def start(self, row):
        """Upload the task's local files, submit it and subscribe to its events; returns the handle."""
        import asyncio
        spec = remote_spec(row['spec'])
        handle = dict((row.get('run') or {}).get('run') or {})
        # From the task's own id (random, never reused): a resubmission after a crash between submit and recording
        # the handle is the same server job. A row without an id (a caller of its own) gets a fresh uuid.
        handle.setdefault('client_id', 'fv-%s' % row['id'] if row.get('id') else str(uuid.uuid4()))
        return await asyncio.to_thread(self._submit, spec, handle)

    def _upload_media(self, value):
        if isinstance(value, dict):
            if isinstance(value.get('path'), str) and os.path.isfile(value['path']):
                answer = self.session.upload(value['path'], os.path.basename(value['path']))
                rest = {k: v for k, v in value.items() if k != 'path'}
                return dict(rest, asset=answer['asset'])
            return {k: self._upload_media(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._upload_media(v) for v in value]
        return value

    def _submit(self, spec, handle):
        if spec.get('media'):
            spec = dict(spec, media=self._upload_media(spec['media']))
        if spec.get('refine_from') and handle.get('refine_job'):
            # The server kept the preview of its first pass for this (G5); it finds it by that job.
            spec = dict({k: v for k, v in spec.items() if k != 'refine_from'}, refine_job=handle['refine_job'])
        answer = self.session.request('submit', dict(spec, client_id=handle['client_id']))
        if answer.get('resend') or not isinstance(answer.get('job'), str):
            raise RuntimeError('The server asked for the request again')
        self._track(answer['job'])
        handle['job'] = answer['job']
        self.session.request('events', dict(job=handle['job']))   # the first event is the current state (G1)
        return handle

    # Reading (cache only) ------------------------------------------------------------------------------
    def _run(self, handle):
        with self.lock:
            return dict(self.runs.get(handle.get('job'), {}))

    def state(self, handle):
        run = self._run(handle)
        event = run.get('event') or {}
        status = event.get('status')
        if status is None:
            return 'unreachable' if getattr(self.session, 'closed', False) else 'pending'
        if status in WAITING:
            return 'pending'
        if status in RUNNING:
            return 'unreachable' if getattr(self.session, 'closed', False) else 'running'
        if status == 'succeeded' and not run.get('fetched') and not run.get('fetch_error'):
            # Made, not here yet (or not since a restart): fetching on this executor's thread; never waited on here.
            if getattr(self.session, 'closed', False) and not run.get('fetching'):
                return 'unreachable'
            job = handle.get('job')
            with self.lock:
                start = not self.runs[job].get('fetching')
                self.runs[job]['fetching'] = True
            if start:
                self.start_thread(lambda: self._fetch(job))
            return 'running'
        return 'finished'

    def history(self, handle):
        run = self._run(handle)
        return run if (run.get('event') or {}).get('status') in TERMINAL else None

    def result(self, handle, history):
        run = history or {}
        status = (run.get('event') or {}).get('status')
        _, relative = self.place(handle.get('job', ''))
        ok = status == 'succeeded' and bool(run.get('fetched'))
        event = run.get('event') or {}
        summary = dict(video=relative, sha256=run.get('sha256'), remote=True,
                       geometry=event.get('geometry') or {}) if ok else None
        return dict(present=history is not None, success=ok,
                    failed=history is not None and not ok and not run.get('fetching'),
                    summary=summary, video=relative if ok else None)

    def error(self, history, handle):
        run = history or {}
        event = run.get('event') or {}
        error = event.get('error') if isinstance(event.get('error'), dict) else {}
        code = run.get('fetch_error') or error.get('code') or ('cancelled' if event.get('status') == 'cancelled'
                                                               else 'unknown')
        code = code if code in CODES or code in ('checksum', 'unreachable') else 'unknown'
        message = MESSAGES.get(code, 'The server could not finish this run (%s).' % code)
        return dict(code=code, message=message, retryable=CODES.get(code, False))

    def position(self, handle):
        value = (self._run(handle).get('event') or {}).get('position')
        return value + 1 if isinstance(value, int) and value >= 0 else None

    def progress(self, handle):
        event = self._run(handle).get('event') or {}
        if not event:
            return None
        message = dict(phase=event.get('phase') or event.get('status'))
        overall = {}
        if isinstance(event.get('percent'), (int, float)):
            overall['fraction'] = max(0., min(1., event['percent'] / 100))
        if isinstance(event.get('eta'), (int, float)):
            overall['remaining_seconds'] = event['eta']   # where the job store reads it, as in ComfyUI's messages
        if overall:
            message['overall'] = overall
        return message

    def preview(self, handle):
        return None   # the gateway sends no frame preview in v1

    def output(self, node):
        return None

    def busy(self):
        return False   # the server's queue is its own; nothing here waits on it

    def snapshot(self):
        with self.lock:
            runs = list(self.runs.items())
        running = [job for job, run in runs if (run.get('event') or {}).get('status') in RUNNING]
        waiting = [job for job, run in runs if (run.get('event') or {}).get('status') in WAITING]
        return running, waiting

    # Acting (own threads) --------------------------------------------------------------------------------
    def cancel(self, handle):
        job = handle.get('job')
        if job:
            self.start_thread(lambda: self._quiet('cancel', dict(job=job)))
        return 'cancelling'

    def release(self, handle, outcome=None):
        """After the result is kept: owe the server its acknowledgement (so it clears the run and sends its
        receipt). The debt is on disk before this returns; sending it is this executor's thread's work."""
        run, job = self._run(handle), handle.get('job')
        sha256 = run.get('sha256') or (self.fetched().get(job) if job else None)
        if outcome == 'succeeded' and job and sha256:
            self._note(dict(job=job, sha256=sha256))
            with self.pending_lock:
                if job in self.acking:
                    return
                self.acking.add(job)
            self.start_thread(lambda: self._acknowledge(job, sha256))

    def _note(self, record, path=None):
        """Append one line to a list (the pending one unless named) and make it durable: a small local write,
        never the network."""
        path = path or self.pending_path
        with self.pending_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            created = not path.exists()
            with open(path, 'a+b') as out:
                out.seek(0, os.SEEK_END)
                if out.tell():
                    out.seek(-1, os.SEEK_END)
                    if out.read(1) != b'\n':
                        out.write(b'\n')   # a line cut short by a crash stays on its own, unread
                out.write((json.dumps(record, sort_keys=True) + '\n').encode('utf-8'))
                out.flush()
                os.fsync(out.fileno())
            if created:
                self._sync_folder()

    def _sync_folder(self):
        """Make a new or replaced file's name durable as well (POSIX; Windows has no folder handle to sync)."""
        try:
            folder = os.open(str(self.pending_path.parent), os.O_RDONLY)
        except (OSError, AttributeError):
            return
        try:
            os.fsync(folder)
        except OSError:
            pass
        finally:
            os.close(folder)

    def _compact(self):
        """At start: keep only what is still owed, written whole and swapped in, so the list never just grows."""
        if not self.pending_path.exists():
            return
        settled = {record['job'] for record in self._records(self.pending_path) if record.get('done')}
        owed = self.pending()
        kept = {job: sha256 for job, sha256 in self.fetched().items() if job not in settled}
        if self.fetched_path.exists():
            temporary = self.fetched_path.with_name(self.fetched_path.name + '.tmp')
            with open(temporary, 'wb') as out:
                for job, sha256 in sorted(kept.items()):
                    out.write((json.dumps(dict(job=job, sha256=sha256), sort_keys=True) + '\n').encode('utf-8'))
                out.flush()
                os.fsync(out.fileno())
            os.replace(temporary, self.fetched_path)
        temporary = self.pending_path.with_name(self.pending_path.name + '.tmp')
        with self.pending_lock:
            with open(temporary, 'wb') as out:
                for job, sha256 in sorted(owed.items()):
                    out.write((json.dumps(dict(job=job, sha256=sha256), sort_keys=True) + '\n').encode('utf-8'))
                out.flush()
                os.fsync(out.fileno())
            os.replace(temporary, self.pending_path)
            self._sync_folder()

    def fetched(self):
        """{job: sha256} of results checked and put in place on this computer."""
        found = {}
        for record in self._records(self.fetched_path):
            if isinstance(record.get('sha256'), str):
                found[record['job']] = record['sha256']
        return found

    @staticmethod
    def _records(path):
        try:
            lines = path.read_text(encoding='utf-8').splitlines()
        except OSError:
            return []
        records = []
        for line in lines:
            try:
                record = json.loads(line)
            except ValueError:
                continue   # a line cut short by a crash: the one before it still counts
            if isinstance(record, dict) and isinstance(record.get('job'), str):
                records.append(record)
        return records

    def pending(self):
        """{job: sha256} of acknowledgements written down and not yet confirmed by the server."""
        owed = {}
        try:
            lines = self.pending_path.read_text(encoding='utf-8').splitlines()
        except OSError:
            return owed
        for line in lines:
            try:
                record = json.loads(line)
            except ValueError:
                continue   # a line cut short by a crash: the one before it still counts
            if not isinstance(record, dict) or not isinstance(record.get('job'), str):
                continue
            if record.get('done'):
                owed.pop(record['job'], None)
            elif isinstance(record.get('sha256'), str):
                owed[record['job']] = record['sha256']
        return owed

    def _send_owed(self):
        for job, sha256 in self.pending().items():
            with self.pending_lock:
                if job in self.acking:
                    continue
                self.acking.add(job)
            self.start_thread(lambda job=job, sha256=sha256: self._acknowledge(job, sha256))

    def _acknowledge(self, job, sha256):
        """Send one owed acknowledgement until the server has it (pauses grow to a minute). A server that has
        already cleared the run (not found, expired, restarted) needs no acknowledgement: that settles it too."""
        delay, attempt = 2., 0
        try:
            while self.attempts is None or attempt < self.attempts:
                attempt += 1
                try:
                    receipt = self.session.request('ack', dict(job=job, sha256=sha256))
                except Exception as error:
                    if getattr(error, 'code', None) in CLEARED:
                        self._note(dict(job=job, done=True, cleared=getattr(error, 'code')))
                        return True
                    receipt = None
                if receipt is not None:
                    with self.lock:
                        self.runs.setdefault(job, {})['receipt'] = receipt
                    self._note(dict(job=job, done=True))
                    return True
                if self.attempts is None or attempt < self.attempts:
                    self.sleep(delay)
                    delay = min(delay * 2, 60.)
            return False
        finally:
            with self.pending_lock:
                self.acking.discard(job)

    def receipt(self, handle):
        return self._run(handle).get('receipt')

    def recover(self, handle):
        """After a restart or a reconnect: subscribe again (the first event is the current state, G1), and send
        any acknowledgement still owed."""
        job = handle.get('job')
        if job and isinstance(job, str) and JOB_ID.fullmatch(job):
            with self.lock:
                self.tracked.add(job)   # a job store row names it: this computer submitted it before the restart
            self.start_thread(lambda: self._subscribe(job))
        self._send_owed()

    def _subscribe(self, job):
        try:
            self.session.request('events', dict(job=job))
        except Exception as error:
            code = getattr(error, 'code', None)
            if code in CLEARED:
                # The server cleared the run (it restarted, or kept it past the agreed time): say so plainly.
                with self.lock:
                    self.runs.setdefault(job, {})['event'] = dict(job=job, status='failed',
                                                                  error=dict(code=CLEARED[code], retryable=False))
            # unreachable: the next reconnect subscribes again

    def resume(self, handle):
        """Fetch again (from the partial file) or ask for events again; the run keeps its handle."""
        job = handle.get('job')
        with self.lock:
            run = self.runs.setdefault(job, {})
            run.pop('fetch_error', None)
            fetch = (run.get('event') or {}).get('status') == 'succeeded' and not run.get('fetched')
            if fetch:
                run['fetching'] = True
        self.start_thread((lambda: self._fetch(job)) if fetch else (lambda: self._subscribe(job)))
        return dict(handle)

    def _quiet(self, method, params):
        try:
            return self.session.request(method, params)
        except Exception:   # unreachable now: the next recover or resume asks again
            return None
