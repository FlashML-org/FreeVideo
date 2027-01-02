"""Music for a cut: one ACE-Step piece made in a one-shot worker after the video model hands back the GPU.

The weights are the image pack's music group, downloaded on first use with the engine's sources
(including ModelScope). The worker takes engine.lock the way a picture does: ComfyUI's idle models and
the resident video cache are released first, and the video model loads again with the next video. A
video that starts meanwhile stops the worker (a video is never kept waiting); the caller waits for it
and composes again.
"""
import json
import logging
from pathlib import Path
import subprocess
import tempfile
import threading
import time

MIN_SECONDS, MAX_SECONDS = 10, 600
WORKER_SECONDS = 1800
POLL_SECONDS = .2
# A worker that fails runs the piece once more in the mode that needs the least of the card and of memory: DiT
# blocks stream from the files one at a time, the same samples as staged and resident, only slower. Memory failures
# take it after the card is given over (oom_guard); a crash or any other failure of the model takes it too, since on
# Windows a card short of memory also fails as a driver or cuBLAS error or as a worker that just exits.
RETRY_MODE = 'stream'
RETRIED = ('inference_failed', 'worker_exit')


class MusicError(Exception):
    def __init__(self, code, reason=None, exception=None):
        super().__init__(code)
        self.code, self.reason, self.exception = code, reason, exception     # exception: the worker's own error, by name


class Preempted(Exception):
    """A video started; nothing was kept."""


class _Active:
    def __init__(self):
        self.lock = threading.Lock()
        self.process = None
        self.preempted = False
        self.idle = threading.Event()
        self.idle.set()


ACTIVE = _Active()


def stop_for_generation(server=None):
    """Called as a video starts: music that is starting or running stops, and engine.lock is free on return."""
    from .. import processes
    with ACTIVE.lock:
        if ACTIVE.idle.is_set():
            return
        ACTIVE.preempted = True
        process = ACTIVE.process
    if process is not None:
        processes.stop(process, grace=5)
    ACTIVE.idle.wait(30)


def ready(model_root):
    from ..image_gen import image_pack
    return image_pack.ready(model_root, group='music')


def install(model_root, engine_root, progress, cancelled):
    """Download what is missing; progress gets a fraction. PackError reasons become music_download_failed."""
    from ..image_gen import image_pack
    def check():
        if cancelled():
            raise InterruptedError('cancelled')
    def moved(value):
        if value.get('phase') == 'download' and value.get('total'):
            progress(min(1., value['done'] / value['total']))
    try:
        image_pack.install(model_root, moved, check, engine_root=engine_root, group='music')
    except image_pack.PackError as error:
        raise MusicError('music_download_failed', error.reason) from error


def environment(root):
    from ..comfy_bridge import source_root
    from ..comfy_environment import isolated_environment
    from .. import processes, resident_process
    env = isolated_environment(root, source_root())
    for name in ('FREEVIDEO_RUNTIME_LOCK_FD', processes.HANDLE_ENV, resident_process.ENV,
                 'FREEVIDEO_PROMPT_PRESTART_WORKER'):
        env.pop(name, None)
    return env


def _yield_gpu(server):
    """What a picture does before it starts: stop idle work and unload ComfyUI's own models."""
    from ..steward import STEWARD
    try:
        STEWARD.make_room('audio', server=server)
    except BlockingIOError:
        raise Preempted() from None


def _result(stream):
    stream.seek(0)
    lines = [line for line in stream.read().decode('utf-8', 'replace').splitlines() if line.startswith('{')]
    try:
        value = json.loads(lines[-1])
        return value if isinstance(value, dict) else {}
    except (IndexError, ValueError):
        return {}


def compose(out, caption, frames, *, seed, quiet=(), fps=24, server=None, cancelled=lambda: False,
            phase=lambda name, fraction=None: None, avoid=()):
    """Write the finished piece (exact length, levelled, faded; MP4 or WAV by out's suffix) to out; returns the worker's numbers.
    avoid: English names of things the music should leave out (music.words).

    Raises Preempted when a video started, InterruptedError when cancelled, MusicError otherwise."""
    from ..comfy_bridge import installation
    root, machine = installation()
    seconds = frames / fps
    if seconds > MAX_SECONDS:
        raise MusicError('invalid_request', 'too_long')
    if not ready(machine['model_root']):
        # The model is a row of the model queue; a piece never starts its download.
        raise MusicError('models_missing', 'music-pack')
    if cancelled():
        raise InterruptedError('cancelled')
    phase('composing')
    with ACTIVE.lock:
        ACTIVE.preempted = False
        ACTIVE.idle.clear()
    from ..tasks.activity import ACTIVITY
    try:
        # Listed while it composes; a video that starts stops it, so it never makes the GPU busy for others.
        with ACTIVITY.using('audio', task='music', owner='music', yields=True):
            from ..oom_guard import Waits, oom_guard
            modes = []

            def run(mode):
                modes.append(mode)
                return _run(out, caption, frames, seconds, seed, quiet, fps, server, cancelled, root, machine, avoid, mode)
            try:
                value = oom_guard('audio', run, RETRY_MODE, server=server, label='music', waits=Waits(
                    'music', device=machine.get('gpu_uuid'), stopped=lambda: cancelled() or ACTIVE.preempted,
                    said=lambda waits: phase('waiting_card' if waits else 'composing')) if machine.get('device_backend') != 'mps' else None)
            except InterruptedError:
                if ACTIVE.preempted and not cancelled():
                    raise Preempted() from None
                raise
            except MusicError as error:
                if error.reason not in RETRIED or RETRY_MODE in modes or cancelled():
                    raise
                logging.warning('[FreeVideo] Music worker failed (%s); composing again in %s mode', error.reason, RETRY_MODE)
                value = run(RETRY_MODE)
            # A second run's times are not this machine's pace (the page's estimate for the next piece).
            return dict(value, retried=True) if len(modes) > 1 and isinstance(value, dict) else value
    except BlockingIOError:
        raise Preempted() from None  # other GPU work holds engine.lock; the caller waits and tries again
    finally:
        with ACTIVE.lock:
            ACTIVE.process = None
            ACTIVE.idle.set()


def _run(out, caption, frames, seconds, seed, quiet, fps, server, cancelled, root, machine, avoid=(), mode=None):
    from ..image_gen import image_pack
    from ..locking import runtime_lock
    from .. import processes, resident_process, slept
    _yield_gpu(server)
    with runtime_lock(Path(root) / 'engine.lock', inherit=False, wait_seconds=10) as descriptor:
        env = environment(root)
        owner = resident_process.OWNER
        if owner.process is not None and owner.process.poll() is None and owner.endpoint:
            env[resident_process.ENV] = str(owner.endpoint)
            try:
                resident_process.release_idle_cache(env, descriptor)
                owner.record(action='released', reason='music_model')
            except resident_process.SessionRestarted:
                pass  # That worker already exited, which is the release we need.
            env.pop(resident_process.ENV, None)
        command = processes.module_command(
            'freevideo_engine.music.worker', '--root', image_pack.base(machine['model_root']) / 'music',
            '--out', out, '--seconds', max(MIN_SECONDS, seconds), '--seed', seed,
            '--frames', frames, '--fps', fps, '--quiet', json.dumps([list(span) for span in quiet]),
            '--device', machine.get('device_backend', 'cuda'), *(('--avoid', json.dumps(list(avoid))) if avoid else ()),
            *(('--mode', mode) if mode else ()))
        command[0] = machine['comfy_python']
        env['FREEVIDEO_RUNTIME_LOCK_FD'] = str(descriptor)
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            with ACTIVE.lock:
                # A video that started while the GPU was being freed gets it first.
                if ACTIVE.preempted:
                    raise Preempted()
                process = processes.popen(command, env=env, stdin=subprocess.PIPE, stdout=output, stderr=errors,
                                          pass_fds=(descriptor,), supervise=True, start_new_session=True)
                ACTIVE.process = process
            try:        # not on the command line, which every program on this computer can read
                with process.stdin as words:
                    words.write((json.dumps(caption) + '\n').encode())
            except OSError:
                pass    # it ended already: its result says why
            clock, timed_out = slept.Awake(), False
            try:
                while process.poll() is None:
                    timed_out = clock() > WORKER_SECONDS
                    if cancelled() or timed_out:
                        break
                    time.sleep(POLL_SECONDS)
            finally:
                # Keep the lease until the whole worker tree has exited.
                if process.poll() is None:
                    processes.stop(process, grace=5)
                process.wait()
                with ACTIVE.lock:
                    ACTIVE.process = None
                    preempted = ACTIVE.preempted
            if preempted:
                raise Preempted()
            if cancelled():
                raise InterruptedError('cancelled')
            value = _result(output)
            if not value.get('ok'):
                errors.seek(0, 2)
                errors.seek(max(0, errors.tell() - 4000))
                logging.warning('[FreeVideo] Music worker failed (exit %s, %s, %s mode): %s', process.returncode,
                                value.get('error') or 'no result', value.get('mode') or mode or 'auto',
                                errors.read().decode('utf-8', 'replace'))
                code = value.get('error')
                raise MusicError('out_of_memory' if code == 'out_of_memory' else 'music_failed',
                                 code if isinstance(code, str) else 'timeout' if timed_out else 'worker_exit',
                                 value.get('exception') or (None if timed_out or not process.returncode or code else 'exit code %d' % process.returncode))
            return value
