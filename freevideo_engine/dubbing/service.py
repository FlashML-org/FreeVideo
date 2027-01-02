"""Dubbing for the editor page, the Agent and the voice change: one job at a time, one interface.

A job takes lines (text and target seconds) and one reference voice, and writes one wav per line
into ComfyUI's input folder (`freevideo-dubbing/<job>/`), where the other tools already find media.
The model runs in its own process, so its memory leaves with it. The model is downloaded on the
first use after the user agreed (`install`).
"""
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import threading
import time
import uuid

from . import backends, pack, voice_list
from .. import known_reasons, slept
from ..disk_space import ran_out
from ..failure_details import error_name
from ..keep_awake import awake_for
from ..prompt_vlm.service import Worker

OUTPUT = 'freevideo-dubbing'
MAX_LINES = 500
MAX_TEXT = 2000         # of one dubbed line, which has at most MAX_SECONDS
MAX_READ = 300_000      # of a text read aloud, about 18 hours: a request holds 1 MB, and a wav file 24 hours
SPEEDS = .5, 2.          # of a text read aloud: every word is still there at both ends
MAX_SECONDS = 120.
MIN_SECONDS = .3
RUN_SECONDS = 300
LINE_SECONDS = 45
RUN_LIMIT = 3600
KEPT_RUNS = 8
ASKS_AGAIN = 3.
LINE_KEYS = ('id', 'seconds', 'target', 'samples', 'onset', 'offset', 'onset_error', 'offset_error', 'error', 'speed',
             'passes', 'stretch', 'fitted', 'warning', 'overrun', 'gain_db', 'reference', 'code')
CODES = {'invalid_request', 'unsupported_media', 'busy', 'model_missing', 'consent_required', 'unknown_job',
         'reference_text_required', 'reference_short', 'no_audio', 'no_text', 'no_voice', 'voice_off'}
KNOWN = {'disk_space', 'download_failed', 'not_published', 'unsupported', 'timeout', 'worker_exit', 'worker_cleanup_failed',
         'out_of_memory', 'model_missing', 'invalid_request', 'reference_text_required', 'reference_short', 'no_voice'}


def _ended(code):
    """The worker ended without a word: its exit code is all there is to name."""
    error = RuntimeError('worker_exit')
    if code:
        error.exception = 'exit code %d' % code
    return error


def reference_of(value, *, required):
    """{file, text, start[, end]} of a job or line reference; None when absent and not required."""
    if value is None and not required:
        return None
    if not isinstance(value, dict) or not isinstance(value.get('file'), str) or not value['file']:
        raise ValueError('invalid_request')
    text = value.get('text', '')
    start = value.get('start', 0)
    end = value.get('end')
    if (not isinstance(text, str) or len(text) > 1000 or isinstance(start, bool)
            or not isinstance(start, (int, float)) or not 0 <= start <= 36000):
        raise ValueError('invalid_request')
    result = dict(file=value['file'], text=text.strip(), start=float(start))
    if end is not None:
        if isinstance(end, bool) or not isinstance(end, (int, float)) or not start < end <= 36000:
            raise ValueError('invalid_request')
        result['end'] = float(end)
    return result


def request(value):
    """The job a page, the Agent or the voice change may send; anything else is refused."""
    if not isinstance(value, dict):
        raise ValueError('invalid_request')
    lines = value.get('lines')
    if not isinstance(lines, list) or not 0 < len(lines) <= MAX_LINES:
        raise ValueError('invalid_request')
    clean = []
    seen = set()
    for index, line in enumerate(lines):
        if not isinstance(line, dict):
            raise ValueError('invalid_request')
        text = line.get('text')
        seconds = line.get('seconds')
        name = str(line.get('id', 'line%03d' % index))
        if (not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT
                or isinstance(seconds, bool) or not isinstance(seconds, (int, float))
                or not MIN_SECONDS <= seconds <= MAX_SECONDS
                or not name or len(name) > 64 or not all(c.isalnum() or c in '-_' for c in name)
                or name in seen):
            raise ValueError('invalid_request')
        seen.add(name)
        row = dict(id=name, text=text.strip(), seconds=float(seconds))
        onset, offset = line.get('onset'), line.get('offset')
        for key, number in (('onset', onset), ('offset', offset)):
            if number is None:
                continue
            if isinstance(number, bool) or not isinstance(number, (int, float)) or not 0 <= number <= seconds + 1e-9:
                raise ValueError('invalid_request')
            row[key] = float(number)
        if row.get('offset', seconds) - row.get('onset', 0.) < MIN_SECONDS / 2:
            raise ValueError('invalid_request')
        if line.get('reference') is not None:
            row['reference'] = reference_of(line['reference'], required=True)
        level = line.get('level')
        if level is not None:
            if isinstance(level, bool) or not isinstance(level, (int, float)) or not 0 < level <= 1:
                raise ValueError('invalid_request')
            row['level'] = float(level)
        instruction = line.get('instruction')
        if instruction not in (None, ''):
            if not isinstance(instruction, str) or len(instruction) > 200:
                raise ValueError('invalid_request')
            row['instruction'] = instruction.strip()
        clean.append(row)
    reference = reference_of(value.get('reference'), required=not all('reference' in row for row in clean))
    result = dict(lines=clean)
    if reference is not None:
        result['reference'] = reference
    seed = value.get('seed')
    if seed is not None:
        if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed < 2**31:
            raise ValueError('invalid_request')
        result['seed'] = seed
    name = value.get('backend')
    if name is not None:
        if name not in backends.names():
            raise ValueError('invalid_request')
        result['backend'] = name
    return result


def readable(text, tone, speed):
    """Whether a text is read in this manner at this speed. Read slower it takes longer: what would not fit into a wav file is
    told before hours of reading, not after them."""
    return (isinstance(tone, str) and len(tone) <= 200 and not isinstance(speed, bool) and isinstance(speed, (int, float))
            and SPEEDS[0] <= speed <= SPEEDS[1] and len(text) <= MAX_READ * min(1., speed / .8))


def reading(value):
    """The text to be read aloud a page may send: read {text, tone, speed} in the voice of `reference`, whose words are not asked for."""
    asked = value.get('read') if isinstance(value, dict) else None
    if not isinstance(asked, dict) or not isinstance(asked.get('text'), str):
        raise ValueError('invalid_request')
    from . import speech
    if not speech.sentences(asked['text']):
        raise ValueError('no_text')
    tone, speed, seed = asked.get('tone') or '', asked.get('speed', 1.), value.get('seed')
    if (not readable(asked['text'], tone, speed)
            or seed is not None and (isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed < 2**31)):
        raise ValueError('invalid_request')
    result = dict(read=dict(text=asked['text'], tone=tone.strip(), speed=float(speed)), reference=reference_of(value.get('reference'), required=True))
    if seed is not None:
        result['seed'] = seed
    return result


class Service:
    def __init__(self, installation, input_directory):
        self.installation = installation
        self.input_directory = input_directory
        self.mutex = threading.Lock()
        self.stop = threading.Event()
        self.state = dict(phase='idle')
        self.key = None
        self.thread = None
        self.process = None
        self.result_expires = 0.
        self.report = {}
        self.keep = False
        self.folder = None
        # Key -> (state, when it goes, folder) of the last few that are over: whoever asked for one may look at it only after the next has begun.
        self.over = {}
        self.refused = None     # when somebody was last told that it is busy
        self.closed = False
        self.settling = threading.Lock()
        self.settler = None
        # Pack name -> the files as they were when its content check failed.
        self.unsettled = {}
        import atexit
        atexit.register(self.close)

    def info(self, wait=True):
        root, _ = self.installation()
        try:
            state = pack.status(root)
        except (OSError, ValueError):
            return dict(ready=False, bytes=0, busy=self.busy(), backends=backends.names(), voice_off=backends.voice_off())
        # The voice change reads the lines with the speech model of the subtitle pack, so one download brings both.
        speech = self.speech_state()
        # Files that are all there but lost their stamp (a copy, a chmod) are not a download.
        stale = []
        if not state['ready'] and pack.present(root):
            stale.append(('dubbing', lambda: [pack.directory(root) / row['file'] for row in pack.rows()],
                          lambda: pack.settle(root)))
        if speech and not speech[0]:
            from .. import subtitle_pack
            if subtitle_pack.present():
                stale.append(('speech', lambda: [subtitle_pack.base() / row['file'] for group in subtitle_pack.GROUPS
                                                 for row in subtitle_pack.rows(group)], subtitle_pack.settle))
        good = self.recheck(stale, wait)
        if 'dubbing' in good:
            state['ready'], state['bytes'] = True, 0
        if speech and not speech[0] and 'speech' not in good:
            state['ready'], state['bytes'] = False, state['bytes'] + speech[1]
        return dict(ready=state['ready'], model=pack.NAME, license=state['license'], bytes=state['bytes'],
                    published=state['published'], supported=state['supported'], busy=self.busy(), backends=backends.names(),
                    voice_off=backends.voice_off())

    def recheck(self, stale, wait):
        """Names of the packs that count as ready: settled now (`wait`), or being settled in the background."""
        pending = []
        for name, files, settle in stale:
            try:
                mark = [(s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_ino) for s in (path.stat() for path in files())]
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if self.unsettled.get(name) != mark:
                pending.append((name, settle, mark))

        def run(name, settle, mark):
            with self.settling:
                if self.unsettled.get(name) == mark:
                    return False
                if settle():
                    self.unsettled.pop(name, None)
                    return True
                self.unsettled[name] = mark
                return False
        if wait:
            return {row[0] for row in pending if run(*row)}
        with self.mutex:
            if pending and (self.settler is None or not self.settler.is_alive()):
                self.settler = threading.Thread(target=lambda: [run(*row) for row in pending],
                                                name='freevideo-dubbing-recheck', daemon=True)
                self.settler.start()
        return {row[0] for row in pending}

    @staticmethod
    def speech_state():
        """(all here, bytes still to download) of the speech pack (runtime, speech, language), or None where it cannot
        be had. The pack lives where the recogniser looks for it (the model folder), not under the dubbing root."""
        from .. import subtitle_pack
        try:
            state = subtitle_pack.status()
            if not state['installable']:
                return None
            groups = [state['groups'][group] for group in subtitle_pack.GROUPS]
            return all(group['ready'] for group in groups), sum(group['bytes'] for group in groups)
        except Exception:
            return None

    def busy(self):
        return self.thread is not None and self.thread.is_alive()

    def wanted(self):
        """Somebody who asks again every second or so was told that it is busy: the canvas's line, which may be long, lets them go first."""
        return self.refused is not None and time.monotonic() - self.refused < ASKS_AGAIN

    def check(self):
        if self.stop.is_set():
            raise InterruptedError('cancelled')

    def progress(self, row):
        with self.mutex:
            self.state.update(row)

    def start(self, action, value, *, trusted=False, keep=False):
        """`trusted`: reference files are absolute paths the caller has already checked (the voice change reads
        its own separated files); `keep`: a cancelled or failed run leaves the finished lines in its folder,
        and the caller removes the folder."""
        if action not in ('install', 'dub', 'read'):
            raise ValueError('invalid_request')
        if self.busy():
            self.refused = time.monotonic()
            raise ValueError('busy')
        root, machine = self.installation()
        if action == 'install':
            if not isinstance(value, dict) or value.get('accept_download') is not True:
                raise ValueError('consent_required')
        else:
            # The person turned the official voice off (settings, plugins): said before anything starts, with its key.
            if not backends.names():
                raise ValueError('voice_off' if backends.voice_off() else 'invalid_request')
            if not pack.settle(root):
                raise ValueError('model_missing')
            value = (reading if action == 'read' else request)(value)
            for item in [value.get('reference')] + [line.get('reference') for line in value.get('lines', ())]:
                if item:
                    item['path'] = item['file'] if trusted and os.path.isabs(item['file']) else self.resolve(item['file'])
        with self.mutex:
            if self.busy():
                raise ValueError('busy')
            if self.key:
                self.over[self.key] = (self.state, self.result_expires, self.folder)
                for old in list(self.over)[:-KEPT_RUNS]:
                    del self.over[old]
            self.key, self.refused = secrets.token_urlsafe(24), None
            self.stop.clear()
            self.result_expires = 0.
            self.state = dict(phase='starting')
            self.report = {}
            self.keep = keep
            self.folder = None
            self.thread = threading.Thread(target=awake_for('dubbing', self.work), args=(root, machine, action, value),
                                           name='freevideo-dubbing', daemon=True)
            self.thread.start()
        return dict(job=self.key)

    def resolve(self, name):
        """A reference inside ComfyUI's input folder; audio, or a video whose sound is used."""
        from ..comfy_assets import media_kind, resolve_assets
        resolved = resolve_assets(json.dumps([dict(file=name, role='reference')]), self.input_directory())
        path = resolved['references'][0]['path']
        if media_kind(path) not in ('audio', 'video'):
            raise ValueError('unsupported_media')
        return path

    def _of(self, key):
        """(state, when it goes, folder, whether it is the one begun last) of a job. Under the mutex."""
        if isinstance(key, str):
            if self.key and secrets.compare_digest(key.encode(), self.key.encode()):
                return self.state, self.result_expires, self.folder, True
            if key in self.over:
                return (*self.over[key], False)
        raise ValueError('unknown_job')

    def status(self, key):
        with self.mutex:
            state, expires, _, last = self._of(key)
            if expires and time.monotonic() > expires:
                state.pop('lines', None)
                state.update(phase='failed', error='expired')
            row = dict(state)
            # Do not announce completion while the runtime lease is still held.
            if last and self.busy() and row.get('phase') in ('complete', 'failed', 'cancelled'):
                row = dict(phase='finishing')
            return row

    def folder_of(self, key):
        """Where a job's files are, for the one who keeps them (`keep`); None where it made none. Never part of an answer to a page."""
        with self.mutex:
            return self._of(key)[2]

    def cancel(self, key):
        with self.mutex:
            if self._of(key)[3]:        # one that is over has nothing to stop, and what goes on now is another's
                self.stop.set()
        return dict(phase='cancelling')

    def close(self):
        self.closed = True
        self.stop.set()
        process = self.process
        if process is not None and process.poll() is None:
            from .. import processes
            processes.stop(process, grace=5)

    def others_at_work(self):
        from ..locking import sound_on_card
        from ..tasks.activity import ACTIVITY
        self.release_others()
        return sound_on_card() is not None or ACTIVITY.busy('image', 'vlm')

    @staticmethod
    def release_others():
        """Give the GPU back: compile, idle image worker, resident engine process, ComfyUI models."""
        from ..steward import STEWARD
        STEWARD.make_room('audio')

    def output_folder(self, key_id):
        base = Path(self.input_directory()) / OUTPUT
        base.mkdir(parents=True, exist_ok=True)
        # Keep the latest few runs; older ones are the page's old results.
        runs = sorted((p for p in base.iterdir() if p.is_dir()), key=lambda p: p.stat().st_mtime)
        for old in runs[:max(0, len(runs) - KEPT_RUNS + 1)]:
            shutil.rmtree(old, ignore_errors=True)
        folder = base / key_id
        folder.mkdir()
        return folder

    def install(self, root):
        """The dubbing model, then the speech model; the progress counts both as one download."""
        from .. import subtitle_pack
        speech = self.speech_state()
        missing = bool(speech and not speech[0])
        extra = speech[1] if missing else 0
        mine = []

        def counted(offset, whole):
            def report(row):
                if 'total' in row:
                    mine.append(row['total'])
                    row = dict(row, done=min(row.get('done', 0) + offset, whole), total=whole)
                self.progress(row)
            return report
        pack.install(root, self.first_segment(extra, mine), self.check)
        if missing:
            first = mine[-1] if mine else 0
            subtitle_pack.install(subtitle_pack.GROUPS, None, counted(first, first + extra), self.check)

    def first_segment(self, extra, mine):
        def report(row):
            if 'total' in row:
                mine.append(row['total'])
                row = dict(row, total=row['total'] + extra)
            self.progress(row)
        return report

    def work(self, root, machine, action, value):
        from .. import subtitle_pack
        from ..locking import after_own, runtime_lock
        from ..monitoring import save
        started = time.monotonic()
        try:
            if action == 'install':
                with runtime_lock(Path(root) / 'dubbing-install.lock', inherit=False):
                    self.check()
                    self.install(root)
                self.check()
                self.progress(dict(phase='complete'))
            else:
                from ..tasks.activity import ACTIVITY
                from ..oom_guard import Waits, oom_guard

                def once(floor):
                    # A picture, a rewrite, music or a split under way is waited for; what is only kept ready is let go.
                    after_own(self.check, self.others_at_work, poll=.5)
                    # Listed while it dubs: it holds the card (and engine.lock) until it ends, so other work waits. Work done
                    # while nobody asks for anything gives way within the seconds waited here, as for music.
                    with ACTIVITY.using('audio', task='dubbing', owner='dubbing'), \
                            runtime_lock(Path(root) / 'engine.lock', inherit=False, wait_seconds=10) as descriptor:
                        self.check()
                        self.dub(root, machine, descriptor, value)
                oom_guard('audio', once, None, label='dubbing', waits=Waits(
                    'other', device=machine.get('gpu_uuid'), stopped=self.stop.is_set,
                    said=lambda waits: self.progress(dict(phase='waiting_card' if waits else 'loading')))
                    if machine.get('device_backend') != 'mps' else None)
        except InterruptedError:
            self.progress(dict(phase='cancelled'))
        except BlockingIOError:
            self.progress(dict(phase='failed', error='busy'))
        except (pack.PackError, subtitle_pack.PackError) as error:
            self.progress(dict(phase='failed', error=error.reason, exception=known_reasons.exception_name(error)))
        except Exception as error:
            reason = str(error)
            if reason not in KNOWN:
                logging.warning('[FreeVideo] Dubbing job %s failed: %s', action, type(error).__name__, exc_info=True)
            # A worker that failed names its own error; else the one that ended the job, with the system's number.
            self.progress(dict(phase='failed', exception=getattr(error, 'exception', None) or error_name(error),
                               error=reason if reason in KNOWN else 'disk_space' if isinstance(error, OSError) and ran_out(error)
                               else 'download_failed' if action == 'install'
                               else 'dub_failed'))
        finally:
            if self.stop.is_set():
                self.progress(dict(phase='cancelled'))
            self.result_expires = time.monotonic() + 600
            # Allowlisted metadata only: never the text, file names or paths.
            report = {key: item for key, item in self.state.items()
                      if key in ('phase', 'error', 'exception', 'timings', 'worker_returncode', 'backend',
                                 'sample_rate', 'reference_seconds', 'loaded_seconds')}
            if self.state.get('lines'):
                report['lines'] = [{key: row.get(key) for key in LINE_KEYS if key not in ('id', 'reference')}
                                   for row in self.state['lines']]
            report.update(schema='freevideo.dubbing', schema_version=1, action=action, created_epoch=time.time(),
                          report_id=uuid.uuid4().hex, elapsed_seconds=time.monotonic() - started)
            self.report = report
            try:
                save(Path(root) / 'dubbing-report.json', report)
            except OSError:
                pass

    @staticmethod
    def environment(root):
        from ..comfy_environment import isolated_environment
        from ..comfy_bridge import source_root
        from .. import processes, resident_process
        env = isolated_environment(root, source_root())
        for name in ('FREEVIDEO_RUNTIME_LOCK_FD', processes.HANDLE_ENV, resident_process.ENV):
            env.pop(name, None)
        return env

    @staticmethod
    def spawn(root, machine, env, descriptor=None):
        from .. import processes
        command = processes.module_command('freevideo_engine.dubbing.worker', pack.directory(root), pack.runtime_path(root) or '')
        command[0] = machine['comfy_python']
        return processes.popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace',
                               pass_fds=() if descriptor is None else (descriptor,),
                               supervise=True, start_new_session=True)

    def dub(self, root, machine, descriptor, value):
        from .. import processes, resident_process
        from . import reference
        import psutil
        env = self.environment(root)
        key_id = uuid.uuid4().hex[:12]
        folder = self.output_folder(key_id)
        self.folder = folder
        self.progress(dict(phase='preparing'))
        extracted = {}

        def extract(ref, name):
            key = (ref['path'], ref['start'], ref.get('end'))
            if key not in extracted:
                wav = folder / name
                span = ref['end'] - ref['start'] if ref.get('end') else backends.MAX_REFERENCE_SECONDS
                try:
                    reference.extract(ref['path'], wav, start=ref['start'], seconds=min(span, backends.MAX_REFERENCE_SECONDS))
                except ValueError as error:
                    if str(error) not in CODES:
                        raise ValueError('unsupported_media') from None
                    extracted[key] = str(error)
                    return extracted[key]
                except Exception:
                    raise ValueError('unsupported_media') from None
                extracted[key] = str(wav)
            return extracted[key]
        job = dict(value, output_dir=str(folder))
        parts = len(value.get('lines', ()))
        if value.get('read'):
            from . import speech
            parts, asked = len(speech.sentences(value['read']['text'])), value['reference']
            try:
                job['reference'] = dict(path=speech.reference(asked['path'], folder, asked['start'], asked.get('end')))
            except Exception as error:
                shutil.rmtree(folder, ignore_errors=True)
                if ran_out(error):
                    raise
                if isinstance(error, speech.TooShort):
                    # How long it is, or the voice in it: rounded down, so that less than a second is never told as 1.0.
                    self.progress(dict(short=dict(seconds=max(.1, int(error.seconds * 10) / 10), voice=error.voice)))
                    raise ValueError('reference_short') from None
                raise ValueError('no_voice' if isinstance(error, speech.NoVoice) or str(error) == 'no_audio' else 'unsupported_media') from None
        elif value.get('reference'):
            made = extract(value['reference'], 'reference.wav')
            if made not in (str(folder / 'reference.wav'),):
                raise ValueError(made)
            job['reference'] = dict(path=made, text=value['reference']['text'])
        job['lines'] = []
        for index, line in enumerate(value.get('lines', ())):
            row = {key: item for key, item in line.items() if key != 'reference'}
            if line.get('reference'):
                made = extract(line['reference'], 'reference-%d.wav' % index)
                if os.path.isfile(made):
                    row['reference'] = dict(path=made, text=line['reference']['text'])
                elif made == 'reference_short' and job.get('reference'):
                    # the job's reference is used, and the line says so
                    row['reference_short'] = True
                else:
                    raise ValueError(made)
            job['lines'].append(row)
        session = Worker(self.spawn(root, machine, env, descriptor))
        child = session.process
        self.process = child
        result = {}
        lines = []
        write_errors = []

        def submit():
            try:
                child.stdin.write(json.dumps(job, ensure_ascii=True))
                child.stdin.close()
            except Exception as error:
                write_errors.append(error)
        writer = threading.Thread(target=submit, daemon=True)

        told = [False]      # the child said how far it is since the last look

        def read_rows():
            import queue
            while True:
                try:
                    row = session.rows.get_nowait()
                except queue.Empty:
                    return
                phase = row.get('phase')
                if phase in ('complete', 'failed', 'cancelled'):
                    result.update(row)
                elif phase == 'line':
                    entry = {key: row[key] for key in LINE_KEYS if key in row}
                    if row.get('file'):
                        entry['file'] = '%s/%s/%s' % (OUTPUT, key_id, row['file'])
                    lines.append(entry)
                    self.progress(dict(phase='synthesizing', index=row.get('index'), count=parts,
                                       lines=list(lines)))
                elif phase in ('loading', 'loaded', 'synthesizing'):
                    told[0] = True
                    self.progress(dict((k, v) for k, v in row.items() if k in ('phase', 'index', 'count', 'seconds')))
        observed = {}
        try:
            writer.start()
            clock, limit = slept.Awake(), min(RUN_LIMIT, RUN_SECONDS + LINE_SECONDS * parts)
            while child.poll() is None:
                read_rows()
                self.check()
                if write_errors:
                    raise write_errors[0]
                if value.get('read') and told[0]:
                    # A text read aloud may be hours long: it is given up when nothing more is heard of it, not for its length.
                    limit, told[0] = max(limit, clock() + RUN_SECONDS), False
                if clock() > limit:
                    raise TimeoutError('timeout')
                try:
                    for process in psutil.Process(child.pid).children(recursive=True):
                        observed[process.pid] = process
                except psutil.Error:
                    pass
                self.stop.wait(.25)
            session.reader.join(timeout=5)
            read_rows()
            self.check()
            if session.reader.is_alive() or not result:
                raise _ended(child.returncode)
            if result.get('phase') == 'failed':
                failed = RuntimeError(result.get('code') if result.get('code') in KNOWN else 'dub_failed')
                failed.exception = result.get('error')
                raise failed
            if result.get('phase') == 'cancelled':
                raise InterruptedError('cancelled')
            if child.returncode:
                raise _ended(child.returncode)
            self.progress(dict(phase='complete', lines=lines, backend=result.get('backend'),
                               sample_rate=result.get('sample_rate'),
                               reference_seconds=result.get('reference_seconds'),
                               worker_returncode=child.returncode))
        finally:
            if child.poll() is None:
                processes.stop(child, grace=15)
            child.wait()
            writer.join(timeout=5)
            session.close()
            self.process = None
            for wav in folder.glob('reference*.wav'):
                try:
                    wav.unlink()
                except OSError:
                    pass
            surviving = []
            for process in observed.values():
                try:
                    if process.is_running() and process.status() != 'zombie':
                        surviving.append(process)
                except psutil.NoSuchProcess:
                    pass
            for process in surviving:
                try:
                    process.kill()
                except psutil.NoSuchProcess:
                    pass
            if surviving:
                psutil.wait_procs(surviving, timeout=5)
                self.progress(dict(error='worker_cleanup_failed'))
            # Failed or cancelled runs leave nothing behind, unless the caller keeps the finished lines.
            if self.state.get('phase') != 'complete' and not self.keep:
                shutil.rmtree(folder, ignore_errors=True)


def register():
    import asyncio
    from aiohttp import web
    from .. import host
    folder_paths = host.folders()
    from ..comfy_bridge import installation
    from ..steward import STEWARD
    server = host.server()
    if server is None or getattr(server, '_freevideo_dubbing', None) is not None:
        return
    service = Service(installation, folder_paths.get_input_directory)
    server._freevideo_dubbing = service
    token = secrets.token_urlsafe(24)

    @server.routes.get('/freevideo/dubbing')
    async def info(request):
        try:
            return web.json_response(dict(await asyncio.to_thread(service.info, False), token=token))
        except (OSError, ValueError):
            return web.json_response(dict(error='setup_required'), status=400)

    @server.routes.get('/freevideo/dubbing/voices')
    async def voices(request):
        rows = await asyncio.to_thread(voice_list.listed)
        return web.json_response(dict(voices=[dict(id=row['id'], url='/freevideo/dubbing/voices/' + row['id']) for row in rows]))

    @server.routes.get('/freevideo/dubbing/voices/{voice}')
    async def voice(request):
        path = await asyncio.to_thread(voice_list.path, request.match_info['voice'])
        return web.Response(status=404) if path is None else web.FileResponse(path)

    @server.routes.post('/freevideo/dubbing/{action}')
    async def action(request):
        if not secrets.compare_digest(request.headers.get('X-FreeVideo-Dubbing', ''), token):
            return web.json_response(dict(error='reload'), status=403)
        try:
            name = request.match_info['action']
            if request.content_length and request.content_length > 1024 * 1024:
                raise ValueError('invalid_request')
            value = await request.json()
            if not isinstance(value, dict):
                raise ValueError('invalid_request')
            if name == 'status':
                result = service.status(value.get('job'))
            elif name == 'cancel':
                result = service.cancel(value.get('job'))
            else:
                if name in ('dub', 'read') and STEWARD.video_ahead(server):
                    raise ValueError('busy')
                if name in ('dub', 'read'):
                    await asyncio.to_thread(pack.settle, service.installation()[0])
                    from .. import subtitle_pack
                    await asyncio.to_thread(subtitle_pack.settle)
                result = service.start(name, value)
            return web.json_response(result)
        except (ValueError, OSError) as error:
            if isinstance(error, OSError):
                logging.warning('[FreeVideo] Dubbing request failed: %s', type(error).__name__, exc_info=True)
            return web.json_response(dict(error=str(error) if str(error) in CODES else 'invalid_media'), status=400)
