"""Optional rewrite and ask jobs; prompts, questions and answers stay in memory, never in job reports."""
import atexit
import contextlib
import json
import logging
import os
from pathlib import Path
import queue
import secrets
import subprocess
import tempfile
import threading
import time
import uuid

from . import assets, rules, skills
from .. import known_reasons
from ..disk_space import ran_out

WORKER_SECONDS = 600      # one run of the model may take this long, the computer's sleep not counted
# For the memory of what was let go to come back (Windows returns it a moment after the exit): at most, and without any more of it.
RAM_WAIT_SECONDS, RAM_QUIET_SECONDS = 20, 4
# A run tried with less memory than its figure stops when the computer has less than this left (read ten times a second).
RAM_FLOOR = 2**29
# Graphics memory left unplanned for the one run that follows a run that was placed and still ran out.
EXTRA_VRAM_RESERVE = 2**30


# What the worker says while it runs, passed on to the page's status; a reverse prompt's describing and camera stages included.
STREAMED_PHASES = ('loading', 'rewriting', 'answering', 'describing', 'camera')

class Worker:
    """One pipe owner across idle imports and the subsequent rewrite."""
    def __init__(self, process):
        self.process = process
        self.started = time.monotonic()
        self.claimed = False
        self.rows = queue.Queue()
        self.ready = threading.Event()
        self.ready_at = None
        self.import_seconds = None
        self.pid = None
        self.cuda_initialized = None
        self.native = dict(stderr_characters=0, out_of_memory=False, cuda_error=False, fatal_python_error=False)
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.error_reader = threading.Thread(target=self.read_errors, daemon=True)
        self.reader.start()
        self.error_reader.start()

    def read(self):
        for line in self.process.stdout:
            if len(line) > 128 * 1024:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            if row.get('phase') == 'ready':
                self.pid = row.get('pid')
                self.cuda_initialized = row.get('cuda_initialized')
                self.import_seconds = row.get('import_seconds')
                self.ready_at = time.monotonic()
                self.ready.set()
            else:
                self.rows.put(row)

    def read_errors(self):
        tail = ''
        for chunk in iter(lambda: self.process.stderr.read(1024), ''):
            self.native['stderr_characters'] += len(chunk)
            content = (tail + chunk).lower()
            for key, phrase in [('out_of_memory', 'out of memory'), ('cuda_error', 'cuda error'),
                                ('fatal_python_error', 'fatal python error')]:
                self.native[key] |= phrase in content
            tail = content[-32:]

    def close(self):
        self.reader.join(timeout=5)
        self.error_reader.join(timeout=5)
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            if not stream.closed:
                stream.close()


def release_resident_models(env, descriptor):
    """Release the generation worker's idle models before the rewrite model loads.

    Returns the readings for the rewrite report: a state, how long the release took and the
    card's free memory around it (numbers and states only, never paths)."""
    from .. import resident_process
    release = dict(idle_release='no_resident_process')
    if not (env.get(resident_process.ENV) and Path(env[resident_process.ENV]).is_file()):
        return release
    before, releasing = resident_process.gpu_memory(None), time.monotonic()
    release['idle_release'] = 'released'
    try:
        resident_process.release_idle_cache(env, descriptor)
        resident_process.OWNER.record(action='released', reason='prompt_model')
    except resident_process.SessionRestarted:
        release['idle_release'] = 'already_exited'  # That worker already exited, which is the release we need.
    env.pop(resident_process.ENV, None)
    after = resident_process.gpu_memory(None)
    release.update(idle_release_seconds=time.monotonic() - releasing,
                   idle_release_gpu_free_before_bytes=before[1] - before[0] if before else None,
                   idle_release_gpu_free_after_bytes=after[1] - after[0] if after else None)
    return release


class Service:
    def __init__(self, installation, input_directory):
        self.installation = installation
        self.input_directory = input_directory
        self.mutex = threading.Lock()
        self.counts_lock = threading.Lock()
        self.stop = threading.Event()
        self.state = {}
        self.key = None
        self.thread = None
        self.process = None
        self.result_expires = 0.
        self.report = {}
        self.ram = None
        self.prewarm = None
        self.prewarm_state = dict(phase='idle', reason='none')
        self.prestart_thread = None
        self.prestart_cleanup_threads = set()
        self.prestart_ticket = 0
        self.closed = False
        self.request_epoch = None
        self.active_worker = None
        self.release_readings = None
        self.card = None        # with several cards: the uuid of the one this job has for itself
        # Set when a run on the Apple GPU had to be repeated on the CPU: later requests of this session
        # go straight to the CPU instead of failing the same way first.
        self.cpu_only = False
        atexit.register(self.close)

    def prestart(self, root, machine, *, generating=False):
        """Schedule imports without a lease or any GPU/model-cache yielding."""
        from ..resident_process import OWNER
        with self.mutex:
            reason = ('not_downloaded' if not assets.ready(root) else
                      'disabled' if self.closed or os.environ.get('FREEVIDEO_PROMPT_PRESTART', '').lower() in ('0', 'off', 'false') else
                      'generating' if generating or self.busy() or OWNER.active else None)
            if reason:
                self.prewarm_state = dict(phase='skipped', reason=reason)
                return dict(self.prewarm_state)
            if self.prewarm is not None and self.prewarm.process.poll() is None:
                return dict(self.prewarm_state)
            if self.prestart_thread is not None and self.prestart_thread.is_alive():
                return dict(self.prewarm_state)
            if self.prewarm is not None:
                expired, self.prewarm = self.prewarm, None
                expired.process.wait()
                expired.close()
            self.prestart_ticket += 1
            ticket = self.prestart_ticket
            self.prewarm_state = dict(phase='starting', reason='none')
            self.prestart_thread = threading.Thread(target=self._prestart, args=(root, machine, ticket),
                                                    name='freevideo-prompt-imports', daemon=True)
            self.prestart_thread.start()
            return dict(self.prewarm_state)

    def _prestart(self, root, machine, ticket):
        from ..resident_process import OWNER
        from .worker import available_memory
        try:
            required = self.ram_bytes(machine) + 2 * 2**30
            available = available_memory()
            env = self.environment(root)
            with self.mutex:
                if ticket != self.prestart_ticket:
                    return
                reason = 'generating' if self.busy() or OWNER.active else 'memory' if available < required else None
                if reason:
                    self.prewarm_state = dict(phase='skipped', reason=reason,
                                             available_bytes=available, required_bytes=required)
                    return
            from .worker import PRESTART_ENV
            env[PRESTART_ENV] = '1'
            session = Worker(self.spawn(root, machine, env))
            with self.mutex:
                admitted = ticket == self.prestart_ticket
                if admitted:
                    self.prewarm = session
                    self.prewarm_state = dict(phase='importing', reason='none')
            if not admitted:
                self._cleanup_prestart(session)
                return
            threading.Thread(target=self._watch_prestart, args=(session,), daemon=True).start()
        except Exception:
            with self.mutex:
                if ticket == self.prestart_ticket:
                    self.prewarm_state = dict(phase='failed', reason='failed')

    def _watch_prestart(self, session):
        while session.process.poll() is None:
            with self.mutex:
                if self.prewarm is not session:
                    return
                if session.ready.is_set():
                    self.prewarm_state = dict(phase='ready', reason='none', import_seconds=session.import_seconds)
            session.ready.wait(.1) if not session.ready.is_set() else time.sleep(.1)
        session.process.wait()
        with self.mutex:
            if self.prewarm is not session:
                return
            self.prewarm = None
            reason = 'idle_exit' if session.process.returncode == 0 else 'failed'
            self.prewarm_state = dict(phase='idle' if reason == 'idle_exit' else 'failed', reason=reason)
        session.close()

    def stop_prestart(self, reason, *, wait=True):
        with self.mutex:
            self.prestart_ticket += 1  # Invalidate an admission check still in progress.
            session, self.prewarm = self.prewarm, None
            self.prewarm_state = dict(phase='stopped', reason=reason)
            if session is not None and not wait:
                cleanup = threading.Thread(target=self._cleanup_prestart, args=(session,),
                                           name='freevideo-prompt-cleanup', daemon=True)
                self.prestart_cleanup_threads.add(cleanup)
                cleanup.start()
                session = None
            cleanups = tuple(self.prestart_cleanup_threads) if wait else ()
            admission = self.prestart_thread if wait else None
        if session is not None:
            self._cleanup_prestart(session)
        for cleanup in cleanups:
            cleanup.join()
        if admission is not None and admission is not threading.current_thread():
            admission.join()  # A spawn in progress must reap its invalidated worker first.

    def _cleanup_prestart(self, session):
        from .. import processes
        try:
            processes.stop(session.process, grace=5)
            session.process.wait()
            session.close()
        finally:
            with self.mutex:
                self.prestart_cleanup_threads.discard(threading.current_thread())

    def environment(self, root):
        from ..comfy_environment import isolated_environment, native_allocator
        from ..comfy_bridge import source_root
        from .worker import PRESTART_ENV
        from .. import processes, resident_process
        env = isolated_environment(root, source_root())
        # No inherited lease, handle, session or prestart mode in an idle worker.
        for name in ('FREEVIDEO_RUNTIME_LOCK_FD', processes.HANDLE_ENV, resident_process.ENV, PRESTART_ENV):
            env.pop(name, None)
        # The placement is planned for the native allocator under the Windows limit. Under ComfyUI's asynchronous one
        # that limit counts only live tensors: its pool keeps the streamed layers' freed copies until the card is full.
        return native_allocator(env)

    @staticmethod
    def spawn(root, machine, env, descriptor=None):
        from .. import processes
        command = processes.module_command('freevideo_engine.prompt_vlm.worker', assets.directory(root))
        command[0] = machine['comfy_python']
        return processes.popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace',
                               pass_fds=() if descriptor is None else (descriptor,),
                               supervise=True, start_new_session=True)

    def info(self, wait=True):
        """wait=False answers from the cheap check, for callers on an event loop or UI thread."""
        root, machine = self.installation()
        try:
            spec = assets.catalog()
        except (OSError, ValueError):
            return dict(ready=False, model='', license='', bytes=0, busy=self.busy(), ram_bytes=self.ram_bytes(machine))
        return dict(ready=assets.settle(root) if wait else assets.ready(root), model=spec['repo'], license=spec['license'],
                    bytes=sum(row['bytes'] for row in spec['files']), busy=self.busy(),
                    ram_bytes=self.ram_bytes(machine), rewrite_seconds=self.rewrite_seconds(root, machine),
                    prestart=self.prewarm_state.get('phase'))

    @staticmethod
    def rewrite_seconds(root, machine):
        """About how long a rewrite takes here, cold and after the prestart (timing.py), for the time beside Generate."""
        from . import timing
        try:
            # The card's name as the time beside Generate reads it: an installation's machine.json names only the
            # device (gpu_uuid); the installer's inventory names the card.
            from ..comfy_bridge import WholeVideoProgress
            from ..effort_forecast import inventory_hardware
            hardware = WholeVideoProgress._hardware(inventory_hardware(machine), machine)
            return timing.estimate(root, hardware)
        except Exception:
            return None

    def ram_bytes(self, machine):
        """Available RAM the model usually needs on this computer, for the download card.

        The worker decides from free VRAM when it loads: 8 GB and larger NVIDIA
        cards keep their layers on the GPU; 6 GB cards stream from RAM the layers
        that do not fit, which needs more of it. Asks the driver once, without CUDA; anything
        unknown states the larger figure.
        """
        if self.ram is None:
            from .worker import APPLE_RAM
            self.ram = APPLE_RAM if machine.get('device_backend') == 'mps' else self.ram_for(None)
            if machine.get('device_backend', 'cuda') == 'cuda':
                from .. import processes
                from ..system import nvidia_smi
                try:
                    rows = [line.split(',') for line in processes.run(
                        [nvidia_smi(), '--query-gpu=uuid,memory.total', '--format=csv,noheader,nounits'],
                        timeout=10, capture_output=True, text=True).stdout.splitlines() if line.strip()]
                    totals = {uuid.strip(): float(mib) for uuid, mib in rows}
                    total = totals.get(machine.get('gpu_uuid')) or (len(totals) == 1 and next(iter(totals.values())))
                    self.ram = self.ram_for(total)
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                    pass
        return self.ram

    @staticmethod
    def ram_for(total):
        """ram_bytes on a card of this many MiB; None: unknown."""
        from .worker import MAPPED_RAM, RESIDENT_RAM, STREAMED_RAM
        return RESIDENT_RAM if total and total >= 7.5 * 1024 else STREAMED_RAM if total and total >= 5.5 * 1024 else MAPPED_RAM

    def ram_on(self, device):
        """ram_bytes on another of the computer's cards (gpu_pool.Device)."""
        return self.ram_for(device.total_bytes / 2**20)

    def busy(self):
        return self.thread is not None and self.thread.is_alive()

    def check(self):
        if self.stop.is_set():
            raise InterruptedError('cancelled')

    def progress(self, row):
        with self.mutex:
            self.state.update(row)

    def start(self, action, value):
        received_epoch = time.time()
        if action not in ('install', 'rewrite', 'ask', 'split', 'reverse'):
            raise ValueError('invalid_request')
        if self.busy():
            raise ValueError('busy')
        if action == 'rewrite' and rules.sends_words_as_typed(value):
            # No rewriting model is loaded or needed: the answer is the words themselves.
            with self.mutex:
                if self.busy():
                    raise ValueError('busy')
                self.key = secrets.token_urlsafe(24)
                self.result_expires = 0.
                self.state = dict(phase='complete', text=value['text'])
                self.report = {}
                self.request_epoch = received_epoch
            return dict(job=self.key)
        root, machine = self.installation()
        if action == 'install':
            if value.get('accept_download') is not True:
                raise ValueError('consent_required')
        elif action == 'ask':
            if not assets.settle(root):
                raise ValueError('model_missing')
            value = self.ask_images(rules.ask_request(value))
        elif action == 'split':
            if not assets.settle(root):
                raise ValueError('model_missing')
            value = rules.split_request(value)
        elif action == 'reverse':
            if not assets.settle(root):
                raise ValueError('model_missing')
            value = rules.reverse_request(value)
            from ..comfy_assets import media_kind, resolve_assets
            resolved = resolve_assets(json.dumps([dict(file=value['file'], role='reference')]), self.input_directory())
            path = resolved['references'][0]['path']
            if media_kind(path) != 'video':
                raise ValueError('unsupported_media')
            value['path'] = path
        else:
            if not assets.settle(root):
                raise ValueError('model_missing')
            value = rules.request(self.without_unopenable(value))
            from ..comfy_assets import resolve_assets
            resolved = resolve_assets(json.dumps([dict(file=row['file'], role=row['role']) for row in value['media']]),
                                      self.input_directory())
            for i, row in enumerate(value['media']):
                path = (resolved['references'][i]['path'] if row['role'] == 'reference'
                        else resolved[row['role']])
                from ..comfy_assets import media_kind
                if media_kind(path) != row['kind']:
                    raise ValueError('unsupported_media')
                row['path'] = path
        with self.mutex:
            if self.busy():
                raise ValueError('busy')
            if action != 'install':
                self.prestart_ticket += 1  # Invalidate pending imports before the worker starts.
            self.key = secrets.token_urlsafe(24)
            self.stop.clear()
            self.result_expires = 0.
            self.state = dict(phase='starting')
            self.report = {}
            self.request_epoch = received_epoch
            self.thread = threading.Thread(target=self.work, args=(root, machine, action, value),
                                           name='freevideo-prompt-vlm', daemon=True)
            self.thread.start()
        return dict(job=self.key)

    def without_unopenable(self, value):
        """Rows from connected load nodes are marked optional: the node's file may be gone or of another kind, and
        then the scene is rewritten without it, keeping its label, as for any connected node the model cannot see."""
        media = value.get('media') if isinstance(value, dict) else None
        if not isinstance(media, list):
            return value
        from ..comfy_assets import resolve_assets, media_kind
        kept = []
        for row in media:
            if not isinstance(row, dict) or 'optional' not in row:
                kept.append(row)
                continue
            if row['optional'] is not True or not isinstance(row.get('file'), str):
                raise ValueError('unsupported_media')
            try:
                path = resolve_assets(json.dumps([dict(file=row['file'], role='reference')]),
                                      self.input_directory())['references'][0]['path']
                if media_kind(path) != row.get('kind', 'image'):
                    continue
            except (ValueError, OSError):
                continue
            kept.append(row)
        return dict(value, media=kept)

    def ask_images(self, value):
        """Resolve every question's images inside ComfyUI input; images only."""
        from ..comfy_assets import resolve_assets, media_kind
        rows = [image for question in value['questions'] for image in question['images']]
        if not rows:
            return value
        resolved = resolve_assets(json.dumps([dict(file=row['file'], role='reference') for row in rows]),
                                  self.input_directory())
        paths = iter(row['path'] for row in resolved['references'])
        for question in value['questions']:
            for image in question['images']:
                image['path'] = next(paths)
                if media_kind(image['path']) != 'image':
                    raise ValueError('unsupported_media')
        return value

    def status(self, key):
        if not isinstance(key, str) or not self.key or not secrets.compare_digest(key, self.key):
            raise ValueError('unknown_job')
        with self.mutex:
            if self.result_expires and time.monotonic() > self.result_expires:
                self.state.pop('text', None)
                self.state.pop('shown', None)
                self.state.pop('answers', None)
                self.state.pop('parts', None)
                self.state.update(phase='failed', error='expired')
            row = dict(self.state)
            # The browser may immediately queue video work or the next rewrite.
            # Do not announce completion while we still hold the runtime lease.
            if self.busy() and row.get('phase') in ('complete', 'failed', 'cancelled'):
                row['phase'] = 'finishing'
                row.pop('text', None)
                row.pop('shown', None)
                row.pop('answers', None)
                row.pop('parts', None)
            return row

    def cancel(self, key):
        self.status(key)
        self.stop.set()
        return dict(phase='cancelling')

    def close(self):
        self.closed = True
        self.stop.set()
        self.stop_prestart('disabled')
        process = self.process
        if process is not None and process.poll() is None:
            from .. import processes
            processes.stop(process, grace=5)

    def video_frames(self, value, folder):
        """The model reads pictures: a reference video is shown as its middle frame. A video from a connected load
        node that cannot be decoded is left out like a missing file; one added in Media is an error."""
        dropped = []
        for row in value.get('media', ()):
            if row.get('kind') != 'video':
                continue
            self.check()
            try:
                from ..agent.media import sample_frames
                row['path'] = sample_frames(row['path'], Path(folder) / str(row['number']), count=1)[0]['path']
            except Exception:
                if not row.get('optional'):
                    raise ValueError('unreadable_video') from None
                dropped.append(row)
        if dropped:
            value['media'] = [row for row in value['media'] if not any(row is gone for gone in dropped)]
            value['mode'] = rules.mode_of([row['role'] for row in value['media']])
        for row in value.get('media', ()):
            row.pop('optional', None)

    def reverse_frames(self, value, folder):
        """Evenly spaced frames of the video with their times; the worker picks how many fit its budget."""
        self.check()
        try:
            from ..agent.media import sample_frames
            rows = sample_frames(value.pop('path'), folder, count=value['frames'], max_side=640)
        except Exception:
            raise ValueError('unreadable_video') from None
        value['frame_files'] = [dict(path=row['path'], seconds=float(row['seconds'])) for row in rows]

    @contextlib.contextmanager
    def lease(self, root, machine, action):
        """(lock descriptor, machine) for one job. With several cards a job goes to one with nothing on it, beside the
        videos on the others; without one, and for an install, it has the whole installation, as on one card."""
        from ..locking import runtime_lock
        from ..tasks.engine_executor import pool
        cards = pool() if action != 'install' else None
        with cards.borrow('vlm', self.ram_on) if cards is not None else contextlib.nullcontext() as device:
            if device is not None:
                from ..comfy_bridge import on_device
                from ..gpu_pool import generation_lease
                with generation_lease(device, wait_seconds=10) as descriptor:
                    self.card = device.uuid
                    try:
                        yield descriptor, on_device(machine, device)
                    finally:
                        self.card = None
                return
            # What was just told to stop (the models loaded at the start) gives the lock back a moment later.
            with runtime_lock(Path(root) / 'engine.lock', inherit=False, wait_seconds=10) as descriptor:
                yield descriptor, machine

    @staticmethod
    def one_card():
        """Whether a job has the whole installation (one card), not one card of several."""
        from ..tasks.engine_executor import pool
        return pool() is None

    def work(self, root, machine, action, value):
        from ..locking import after_own, runtime_lock
        from ..monitoring import save
        started = time.monotonic()
        try:
            from ..steward import STEWARD
            # An install needs only engine.lock; loading the model also needs the card.
            if action != 'install' and self.one_card():
                # Music, split sound or a voice under way: it ends by itself, and a rewrite that gave up beside it was
                # told of as short of resources.
                after_own(self.check)
            STEWARD.make_room('setup' if action == 'install' else 'vlm')
            if action == 'install':
                with self.lease(root, machine, action):
                    self.check()
                    # The launcher's background download writes the same partial files under this lock.
                    with runtime_lock(Path(root) / 'prompt-vlm-install.lock', inherit=False):
                        assets.install(root, self.progress, self.check)
                    self.check()
                    self.progress(dict(phase='complete'))
            else:
                with tempfile.TemporaryDirectory(prefix='freevideo-prompt-', ignore_cleanup_errors=True) as frames:
                    self.answer(root, machine, action, value, frames)
        except InterruptedError:
            self.progress(dict(phase='cancelled'))
        except BlockingIOError:
            self.progress(dict(phase='failed', error='busy'))
        except Exception as error:
            known = {'disk_space', 'ram_space', 'unreadable_video', 'rewrite_failed', 'split_failed', 'worker_exit', 'timeout', 'worker_cleanup_failed'}
            # An output check names what failed in `output_rejection`; only a rewrite reports it as invalid_output,
            # the other jobs keep their own failure codes.
            rejected = isinstance(error, rules.InvalidOutput) and action not in ('ask', 'split', 'reverse')
            if str(error) not in known and not rejected:
                logging.warning('[FreeVideo] Prompt model job %s failed: %s', action, type(error).__name__, exc_info=True)
            self.progress(dict(phase='failed', error='invalid_output' if rejected
                               else str(error) if str(error) in known
                               else 'disk_space' if ran_out(error)
                               else 'download_failed' if action == 'install'
                               else 'ask_failed' if action == 'ask' else 'split_failed' if action == 'split' else 'reverse_failed' if action == 'reverse'
                               else 'rewrite_failed',
                               exception=known_reasons.exception_name(error) if action == 'install' else type(error).__name__,
                               **({'output_rejection': error.details} if isinstance(error, rules.InvalidOutput) else {})))
        finally:
            if action != 'install':
                self.stop_prestart(self.prewarm_state.get('reason', 'none'))
            if self.stop.is_set():
                self.progress(dict(phase='cancelled'))
            self.result_expires = time.monotonic() + 600
            try:
                counts = self.count_checks(root, action)
                if counts:
                    self.progress(dict(check_counts=counts))
            except Exception:  # the counts are a nicety: whatever is wrong with them must not stop the report below
                logging.warning('[FreeVideo] Could not update the prompt check counts', exc_info=True)
            # Allowlisted metadata only, never original/rewritten text or input paths.
            # Output rejections contain condition IDs, counts, typed media labels and retry flags only;
            # `context` (a request past the input limit) holds whole numbers only.
            report = {key: item for key, item in self.state.items()
                      if key in ('phase', 'error', 'exception', 'error_details', 'oom_source', 'timings', 'diagnostics',
                                 'resources', 'cleanup', 'worker_returncode', 'output_rejection', 'context', 'gpu_wait', 'ram_wait', 'waited_for_card',
                                 'check_counts')}
            try:
                spec = assets.catalog()
            except (OSError, ValueError):
                spec = dict(repo='', revision='')
            report.update(schema='freevideo.prompt-vlm', schema_version=2, action=action,
                          created_epoch=time.time(), report_id=uuid.uuid4().hex,
                          elapsed_seconds=time.monotonic() - started, model=spec['repo'],
                          model_revision=spec['revision'])
            self.report = report
            try:
                directory = Path(root) / 'prompt-vlm-runs' / report['report_id']
                save(directory / 'prompt-rewrite.json', report)
                save(Path(root) / 'prompt-vlm-report.json', report)
                if action == 'rewrite':
                    from ..comfy_progress import REPORTS
                    self.progress(dict(rewrite_report_id=report['report_id'],
                                       report_id=REPORTS.register(directory / 'video.mp4')))
            except OSError:
                pass

    def count_checks(self, root, action):
        """Add this job to the check counts kept beside the model files (numbers only) and return them."""
        from ..monitoring import save
        path = Path(root) / 'prompt-vlm-check-counts.json'
        with self.counts_lock:
            try:
                counts = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                counts = {}
            with self.mutex:
                state = dict(self.state)
            before = json.dumps(counts, sort_keys=True)
            updated = rules.count_checks(counts, action, state, time.strftime('%Y-%m-%d', time.gmtime()))
            if updated and json.dumps(updated, sort_keys=True) != before:
                save(path, updated)
            return updated

    def answer(self, root, machine, action, value, frames):
        """One job with the model, from the lease on: where the card has no room for it, the lease is given back, so that
        what needs less goes on, and it is made again by itself once there is room (card_wait)."""
        kept, card = {}, machine
        while True:
            try:
                with self.lease(root, machine, action) as (descriptor, card):
                    self.check()
                    if not kept:
                        if action == 'reverse':
                            self.reverse_frames(value, frames)
                        else:
                            self.video_frames(value, frames)
                    short = self.infer(root, card, descriptor, kept.pop('value', value), kept)
            except BlockingIOError:
                if 'wait' not in kept:
                    raise
                # A video of ours took the card as it was free: this one comes after it.
                self.progress(dict(phase='waiting_gpu'))
                self.stop.wait(2)
                self.check()
                continue
            if short is None or not self.wait_for_card(card, short, kept):
                return
            self.give_card()

    def wait_for_card(self, machine, short, kept):
        """True once it is worth another run; False where that would not help, and the page is told. `short` is infer()'s."""
        from ..card_wait import AGAIN, CANCELLED, Wait
        outcome = None
        if machine.get('device_backend') != 'mps':      # a Mac's graphics memory is its system memory: make_ram
            wait = kept.setdefault('wait', Wait(machine.get('gpu_uuid'), 'prompt'))
            waited = []
            def said(seconds):
                waited.append(seconds)
                self.progress(dict(phase='waiting_gpu'))
            outcome = wait.again(need=short['need'], stopped=self.stop.is_set, said=said)
            self.progress(dict(waited_for_card=wait.record()))
            if outcome == CANCELLED:
                raise InterruptedError('cancelled')
            if outcome == AGAIN and not waited:
                # Nobody else holds the card: it is our own plan that was too much for it. The next one keeps less there; where
                # not even the least had a place, it is tried once more, in case somebody had just left, and then said.
                if short['placed']:
                    kept['extra'] = min(kept.get('extra', 0) + EXTRA_VRAM_RESERVE, 4 * 2**30)
                else:
                    kept['alone'] = kept.get('alone', 0) + 1
            if outcome == AGAIN and kept.get('alone', 0) <= 1:
                self.again()
                return True
        failure = dict(short['said'], phase='failed', error='out_of_memory', gpu_holders=self.gpu_holders(machine))
        # How much more the model needed than it could use: the page says when closing the listed programs cannot free it.
        if short['short'] is not None:
            failure['gpu_short_bytes'] = short['short']
        self.progress(failure)
        return False

    def infer(self, root, machine, descriptor, value, kept):
        """Run the worker until it is settled (None) or there is no room on the card for the least it takes: then what
        wait_for_card asks for. `kept`: what one job knows of the runs it made before, filled here."""
        first = not kept
        kept.setdefault('reruns', 0)
        room_made = kept.get('room_made', False)
        exclusive = kept.get('exclusive', False)
        if kept.get('extra'):
            value = dict(value, _extra_vram_reserve_bytes=kept['extra'])
        if first:
            self.release_readings = None
            if machine.get('device_backend') == 'mps':
                self.make_room_on_mac()
        while True:
            # A claimed idle worker has no inherited lease. Keep the parent's lease
            # through bounded cleanup, including failures before request submission.
            try:
                self._infer(root, machine, descriptor, value)
            finally:
                session = self.active_worker
                if session is not None:
                    from .. import processes
                    processes.stop(session.process, grace=5)
                    session.process.wait()
                    session.close()
                    self.active_worker = None
                    self.process = None
            if self.state.get('phase') == 'failed' and self.state.get('error') == 'ram_space' and not value.get('_try_ram'):
                enough = False if room_made else self.make_ram()
                if enough is None:
                    return
                room_made = kept['room_made'] = True
                if not enough:
                    # Still less than the figure, with nothing of ours left to end: it is tried, and stopped only when
                    # the computer's memory really runs out (RAM_FLOOR).
                    value = dict(value, _try_ram=True)
                self.again()
                continue
            if self.state.get('phase') != 'failed' or self.state.get('error') != 'out_of_memory':
                if exclusive and self.state.get('phase') != 'failed':
                    from ..oom_guard import record
                    record('vlm', 'prompt_model', 'out_of_memory')
                return
            stats = self.state.get('diagnostics') or {}
            placed = type(stats.get('gpu_free_before_load_bytes')) is int and not stats.get('placement_refused') and \
                type(stats.get('gpu_free_needed_bytes')) is not int
            if placed and not kept.get('extra') and not self.stop.is_set():
                # The model was placed and then ran out of memory (graphics memory outside the
                # allocator, or a program that grew): run again once with more left over.
                kept['extra'] = EXTRA_VRAM_RESERVE
                value = dict(value, _extra_vram_reserve_bytes=kept['extra'])
                kept['reruns'] += 1
                self.progress(dict(gpu_wait=dict(oom_reruns=kept['reruns'])))
                self.again()
                continue
            if stats.get('placement_refused') and not value.get('_try_card') and not self.stop.is_set() and self.give_card():
                # The figures refused it: every idle model of ours is let go, and the run is made, whatever they say then.
                exclusive = kept['exclusive'] = True
                value = dict(value, _try_card=True)
                self.again()
                continue
            needed, free = stats.get('gpu_free_needed_bytes'), stats.get('gpu_allocator_budget_bytes')
            short = needed - free if type(needed) is int and type(free) is int and needed > free else None
            if short is None and not exclusive and not self.stop.is_set() and self.give_card():
                # Every idle model is let go and the card is this model's alone.
                exclusive = kept['exclusive'] = True
                self.again()
                continue
            kept['value'] = value
            from .worker import NON_ALLOCATOR_VRAM
            with self.mutex:
                said = {key: self.state[key] for key in ('exception', 'error_details', 'oom_source') if key in self.state}
            self.again()        # no failure yet
            return dict(need=needed + NON_ALLOCATOR_VRAM if type(needed) is int else None, short=short, placed=placed, said=said)

    def again(self):
        """The state of a run that is made again: the failure is gone from it, and the page goes on waiting."""
        with self.mutex:
            for key in ('error', 'exception', 'error_details', 'oom_source', 'gpu_holders', 'gpu_short_bytes'):
                self.state.pop(key, None)
            self.state['phase'] = 'loading'

    def make_room_on_mac(self):
        """A Mac's graphics memory is its system memory: what an idle video model holds would push the prompt model down to
        int8 rows, so that is let go first, as long as the whole model does not fit beside it."""
        from ..tasks import engine_executor
        from .worker import MAPPED_RAM, available_memory
        try:
            before = available_memory()
            if before >= MAPPED_RAM or not self.give_card() or not engine_executor.release_idle('prompt_model_memory')['released']:
                return
            free, enough = self.wait_for_ram(MAPPED_RAM)
            self.progress(dict(ram_room=dict(before_bytes=before, free_bytes=free, enough=enough)))
        except InterruptedError:
            raise
        except Exception:
            logging.warning('[FreeVideo] Could not free memory for the prompt model', exc_info=True)

    def wait_for_ram(self, needed):
        """(free bytes, whether they are `needed`) once memory just let go has come back, or stopped coming."""
        from .worker import available_memory
        since = gained = time.monotonic()
        most = 0
        while (free := available_memory()) < needed:
            now = time.monotonic()
            if free > most + 2**26:
                most, gained = free, now
            if now - since >= RAM_WAIT_SECONDS or now - gained >= RAM_QUIET_SECONDS:
                break
            self.check()
            self.stop.wait(.5)
        return free, free >= needed

    def make_ram(self):
        """The model found too little system memory: end what is idle, the video worker's own process included, and wait for
        that memory to come back. True when there is enough now, False when there is not; None when nothing could be let go (a
        video holds the card), and then the state holds the failure."""
        from ..tasks import engine_executor
        with self.mutex:
            failed = {key: self.state.pop(key) for key in ('error', 'exception', 'error_details') if key in self.state}
            self.state['phase'] = 'loading'      # the page goes on waiting meanwhile
        stats = self.state.get('diagnostics') or {}
        needed, found = stats.get('ram_required_bytes'), stats.get('ram_available_bytes')
        released, since, free = False, time.monotonic(), None
        try:
            if type(needed) is int and self.give_card():
                released = bool(engine_executor.release_idle('prompt_model_memory')['released'])      # on every card
                if type(found) is int:      # a model read whole is measured after its imports: this process still sees that memory as free
                    needed += max(0, (stats.get('available_memory_at_start_bytes') or 0) - found)
                free, _ = self.wait_for_ram(needed)
        except InterruptedError:
            raise
        except Exception:
            logging.warning('[FreeVideo] Could not free memory for the prompt model', exc_info=True)
        enough = None if free is None else free >= needed
        self.progress(dict(ram_wait=dict(released=released, seconds=time.monotonic() - since, free_bytes=free, enough=bool(enough))))
        if enough is None:
            self.progress(dict(phase='failed', **failed))
        return enough

    def give_card(self):
        """Let go of every idle model on the card before the last try; False when a video holds the card."""
        from ..steward import STEWARD
        try:
            STEWARD.give_card('vlm', server=None)
        except BlockingIOError:
            return False
        except Exception:
            logging.warning('[FreeVideo] Could not free the card for the prompt model', exc_info=True)
        return True

    @staticmethod
    def gpu_holders(machine):
        """Other programs holding GPU memory, for the page only; None when unknown."""
        from ..gpu_holders import holders
        try:
            return holders(machine.get('gpu_uuid'))
        except Exception:
            return None

    def _infer(self, root, machine, descriptor, value):
        from .. import processes, slept
        from .. import resident_process
        from ..ram import ProcessMemory
        from .worker import available_memory, process_memory
        import psutil
        env = self.environment(root)
        if self.card is not None:
            env['CUDA_VISIBLE_DEVICES'], env['CUDA_DEVICE_ORDER'] = self.card, 'PCI_BUS_ID'
            self.stop_prestart('other_card')     # the one started ahead sees the installation's card
        owner = resident_process.OWNER
        if owner.process is not None and owner.process.poll() is None and owner.endpoint:
            env[resident_process.ENV] = str(owner.endpoint)
        release = release_resident_models(env, descriptor)
        # A run again after waiting has nothing left to release; the report keeps the first attempt's.
        if release['idle_release'] != 'no_resident_process':
            self.release_readings = release
        elif self.release_readings:
            release = self.release_readings
        expired = None
        with self.mutex:
            session, self.prewarm = self.prewarm, None
            reason = self.prewarm_state.get('reason', 'none')
            if reason == 'none' and os.environ.get('FREEVIDEO_PROMPT_PRESTART', '').lower() in ('0', 'off', 'false'):
                reason = 'disabled'
            if session is not None and session.process.poll() is not None:
                expired, session = session, None
                reason = 'idle_exit' if expired.process.returncode == 0 else 'failed'
            if session is not None:
                session.claimed = True
                self.active_worker = session
                self.process = session.process
        if expired is not None:
            expired.process.wait()
            expired.close()
        prewarm = 'cold' if session is None else 'used' if session.ready.is_set() else 'waited'
        diagnostics = dict(prewarm=prewarm, prewarm_reason=reason if prewarm == 'cold' else 'none',
                           prewarm_age_seconds=time.monotonic() - session.started if session else None,
                           prewarm_import_seconds=session.import_seconds if session else None,
                           request_to_first_output_seconds=None, **release)
        footprint = dict(prewarm_rss_bytes=None, prewarm_private_bytes=None)
        if session is not None:
            try:
                pid = session.pid
                if pid is None:
                    children = psutil.Process(session.process.pid).children(recursive=True)
                    if not children:
                        raise RuntimeError('Worker PID not visible yet')
                    pid = children[0].pid
                own = process_memory(pid)
                footprint.update(prewarm_rss_bytes=own['rss_bytes'], prewarm_private_bytes=own['private_bytes'],
                                 prewarm_memory_metric=own['metric'])
                if 'private_working_set_bytes' in own:
                    footprint.update(prewarm_private_working_set_bytes=own['private_working_set_bytes'],
                                     prewarm_private_commit_bytes=own['private_commit_bytes'])
            except (psutil.Error, OSError, RuntimeError):
                footprint['prewarm_memory_unavailable'] = True
        else:
            session = Worker(self.spawn(root, machine, env, descriptor))
            self.active_worker = session
        child = session.process
        self.process = child
        memory = ProcessMemory()
        memory_errors = 0
        next_sample = 0.
        observed = {}
        result = {}
        result_received_at = []
        sent_at = time.monotonic()
        write_errors = []
        def submit():
            try:
                request = dict(value)
                if self.cpu_only:
                    request['_cpu_only'] = True
                if prewarm != 'cold':
                    request['_prewarm'] = dict(sent_epoch=time.time())
                child.stdin.write(json.dumps(request, ensure_ascii=True))
                child.stdin.close()
            except Exception as error:
                write_errors.append(error)
        writer = threading.Thread(target=submit, daemon=True)
        def read_rows():
            while True:
                try:
                    row = session.rows.get_nowait()
                except queue.Empty:
                    return
                stats = dict(row.get('diagnostics') or {})
                if prewarm != 'cold':
                    waited = max(0., (session.ready_at or time.monotonic()) - sent_at) if prewarm == 'waited' else 0.
                    diagnostics.update(prewarm_import_seconds=session.import_seconds,
                                       prewarm_wait_seconds=waited, import_seconds=waited)
                if stats.get('first_output_epoch') is not None and self.request_epoch is not None:
                    diagnostics['request_to_first_output_seconds'] = max(0., stats['first_output_epoch'] - self.request_epoch)
                row['diagnostics'] = dict(stats, **diagnostics)
                if row.get('phase') in ('complete', 'failed'):
                    result.update(row)
                    result_received_at[:] = [time.monotonic()]
                elif row.get('phase') in STREAMED_PHASES:
                    self.progress(row)
        try:
            writer.start()
            clock = slept.Awake()
            while child.poll() is None:
                read_rows()
                self.check()
                if write_errors:
                    raise write_errors[0]
                if clock() > WORKER_SECONDS:
                    raise TimeoutError('timeout')
                if value.get('_try_ram') and available_memory() < RAM_FLOOR:
                    raise ValueError('ram_space')
                if time.monotonic() >= next_sample:
                    try:
                        memory.sample(child.pid)
                    except (OSError, RuntimeError):
                        memory_errors += 1
                    # Track identity, not only PIDs, to verify descendants after
                    # cancellation. Observation failure is diagnostic, not fatal.
                    try:
                        for process in psutil.Process(child.pid).children(recursive=True):
                            observed[process.pid] = process
                    except psutil.Error:
                        memory_errors += 1
                    next_sample = time.monotonic() + .5
                self.stop.wait(.1)
            session.reader.join(timeout=5)
            read_rows()
            self.check()
            if session.reader.is_alive() or not result or child.returncode and result.get('phase') == 'complete':
                raise RuntimeError('worker_exit')
            # Whatever becomes of this answer (a failure, or text the checks below refuse), the Apple GPU already failed once.
            if (result.get('diagnostics') or {}).get('execution_fallback') == 'apple_gpu':
                self.cpu_only = True
            if result.get('phase') == 'complete':
                if value.get('mode') == 'ask':
                    rules.validate_answers(result.get('answers'), value)
                elif value.get('mode') == 'split':
                    rules.validate_parts(result.get('parts'), value)
                elif value.get('mode') == 'image':
                    rules.validate_image(result.get('text'), value)
                elif value.get('mode') == 'reverse':
                    rules.validate_reverse(result.get('text'), value)
                elif (any((result.get('diagnostics') or {}).get(name) for name in ('timing_kept_original', 'subject_kept_original'))
                      and result.get('text') == value['text']):
                    pass        # The user's own text, given back with the reason (worker.own_words): no rewrite, so without its sections.
                else:
                    try:
                        rules.validate_output(result.get('text'), value)
                    except rules.InvalidOutput as error:
                        stats = result.get('diagnostics') or {}
                        error.details['retried'] = bool(stats.get('media_retry') or stats.get('picture_retry')
                                                       or stats.get('dialogue_retry') or stats.get('timestamp_retry') or stats.get('left_words_retry'))
                        self.progress(dict(diagnostics=stats))
                        raise
            chosen = value.get('skills') if result.get('phase') == 'complete' else None
            self.progress(dict(result, worker_returncode=child.returncode,
                               **({'skills': skills.told(chosen, result.get('diagnostics') or {})} if chosen else {})))
        finally:
            releasing = result_received_at[0] if result_received_at else time.monotonic()
            if child.poll() is None:
                # Killing only the Linux supervisor bypasses its descendant
                # cleanup. Stop the owned group/Windows Job and wait instead;
                # the worker finishes its current GPU operation and exits.
                processes.stop(child, grace=15)
            child.wait()
            writer.join(timeout=5)
            session.close()
            surviving = []
            for process in observed.values():
                try:
                    if process.is_running() and process.status() != 'zombie':
                        surviving.append(process)
                except psutil.NoSuchProcess:
                    pass
            if surviving:
                for process in surviving:
                    try:
                        process.kill()
                    except psutil.NoSuchProcess:
                        pass
                _, surviving = psutil.wait_procs(surviving, timeout=5)
            resource = {key: item for key, item in memory.result().items()
                        if item is None or type(item) in (int, float, bool) or key == 'ram_guard_metric'}
            resource.update(sample_errors=memory_errors, poll_interval_seconds=.5,
                            scope='Sampled worker tree, not an enforced RAM limit', native_exit=session.native,
                            **footprint)
            self.progress(dict(resources=resource, diagnostics=self.state.get('diagnostics') or diagnostics,
                               worker_returncode=child.returncode,
                               cleanup=dict(supervisor_exited=child.poll() is not None,
                                            observed_descendants=len(observed), remaining_descendants=len(surviving),
                                            seconds=time.monotonic() - releasing,
                                            model_retained=bool(surviving), kv_retained=bool(surviving),
                                            release_basis='Process exit; sampled descendant identities',
                                            verified=not surviving)))
            self.process = None
            if surviving:
                raise RuntimeError('worker_cleanup_failed')


def stop_prestart_for_generation(server):
    service = getattr(server, '_freevideo_prompt_vlm', None)
    if service is not None:
        service.stop_prestart('generating', wait=False)


def register():
    import asyncio
    from aiohttp import web
    from .. import host
    folder_paths = host.folders()
    from ..comfy_bridge import installation
    from ..steward import STEWARD
    server = host.server()
    if server is None or getattr(server, '_freevideo_prompt_vlm', None) is not None:
        return
    service = Service(installation, folder_paths.get_input_directory)
    server._freevideo_prompt_vlm = service
    # One card: ComfyUI's own queue rewrites the waiting requests that carry a rewrite before it runs the first of them.
    from ..queued_rewrite import install_native
    install_native(server)
    token = secrets.token_urlsafe(24)

    @server.routes.get('/freevideo/prompt-vlm')
    async def info(request):
        try:
            return web.json_response(dict(await asyncio.to_thread(service.info), token=token))
        except (OSError, ValueError):
            return web.json_response(dict(error='setup_required'), status=400)

    @server.routes.post('/freevideo/prompt-vlm/{action}')
    async def action(request):
        if not secrets.compare_digest(request.headers.get('X-FreeVideo-Prompt', ''), token):
            return web.json_response(dict(error='reload'), status=403)
        try:
            name = request.match_info['action']
            # Ask jobs carry up to eight questions, a rewrite its writing styles.
            limit = dict(ask=512, rewrite=1024).get(name, 128) * 1024
            if request.content_length and request.content_length > limit:
                raise ValueError('invalid_request')
            value = await request.json()
            if not isinstance(value, dict):
                raise ValueError('invalid_request')
            if name == 'status':
                result = service.status(value.get('job'))
            elif name == 'cancel':
                result = service.cancel(value.get('job'))
            elif name == 'prestart':
                root, machine = service.installation()
                result = dict(state=service.prestart(root, machine, generating=STEWARD.video_busy(server)))
            else:
                if STEWARD.video_ahead(server):
                    raise ValueError('busy')
                if name in ('ask', 'split', 'rewrite', 'reverse'):
                    # A moved modified time is checked by content here, off the event loop;
                    # start() then finds the remembered answer.
                    await asyncio.to_thread(assets.settle, service.installation()[0])
                result = service.start(name, value)
            return web.json_response(result)
        except (ValueError, OSError) as error:
            if isinstance(error, OSError):
                logging.warning('[FreeVideo] Prompt model request failed: %s', type(error).__name__, exc_info=True)
            codes = {'invalid_request', 'invalid_prompt', 'invalid_duration', 'too_many_images',
                     'unsupported_media', 'mixed_media', 'busy', 'model_missing', 'consent_required', 'unknown_job', 'invalid_skills'}
            return web.json_response(dict(error=str(error) if str(error) in codes else 'invalid_media'), status=400)
