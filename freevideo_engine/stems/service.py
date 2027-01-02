"""Audio separation for a clip: dialogue, music and ambience written by a one-shot worker under engine.lock.

The weights are the image pack's stems group, downloaded on first use. The worker takes the GPU the way
music does and stops when a video starts (a video is never kept waiting); the caller waits and asks again.
The feature is offered with any NVIDIA GPU and never on macOS. The size of the card refuses nothing: the work is
tried, in smaller parts when the card is full, and after the card was given over to it, on the processor.
"""
import logging
from pathlib import Path
import platform
import subprocess
import tempfile
import time

from .. import known_reasons
from ..music.service import Preempted, _Active, _result, _yield_gpu, environment
from .worker import PROGRESS

# A worker that comes no further for this long is ended. Not a limit on the whole: the processor takes minutes for each
# minute of sound.
WORKER_SECONDS = 1800
POLL_SECONDS = .2
WEIGHTS = 'stems/bandit_plus_cocktail.pt'


class StemsError(Exception):
    def __init__(self, code, reason=None, exception=None):
        super().__init__(code)
        self.code, self.reason, self.exception = code, reason, exception     # exception: the worker's own error, by name


ACTIVE = _Active()


def stop_for_generation(server=None):
    """Called as a video starts: a separation that is starting or running stops, and engine.lock is free on return."""
    from .. import processes
    with ACTIVE.lock:
        if ACTIVE.idle.is_set():
            return
        ACTIVE.preempted = True
        process = ACTIVE.process
    if process is not None:
        processes.stop(process, grace=5)
    ACTIVE.idle.wait(30)


def gpu_total_gib(uuid=None):
    """Physical memory in GiB of the GPU FreeVideo uses (the first one when its UUID is unknown), or None when unreadable.

    A reading is kept for the session; a failed one is tried again after RETRY_SECONDS, and waits at most 3 s."""
    key = str(uuid or 0)
    kept = _TOTAL.get(key)
    if kept is not None and (kept[0] is not None or time.monotonic() < kept[1]):
        return kept[0]
    try:
        out = subprocess.run(['nvidia-smi', '--query-gpu=memory.total', '--format=csv,noheader,nounits', '-i', key],
                             capture_output=True, text=True, timeout=3, check=True).stdout
        value = float(out.split()[0]) / 1024
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        value = None
    _TOTAL[key] = (value, time.monotonic() + RETRY_SECONDS)
    return value


RETRY_SECONDS = 30
_TOTAL = {}


def supported(vram_gib, system=None, total=None, uuid=None, nvidia=False):
    """Whether the entry is offered: CUDA only, so not on macOS, with a card that answers. Its size does not matter.

    vram_gib is the limit a user may have set (normally None); a card is known by it too. `nvidia`: setup wrote down an
    NVIDIA card. Then nvidia-smi is not asked: on a busy computer it answers too late, and the entry was away for as long
    as the page stayed open."""
    if (system or platform.system()) == 'Darwin':
        return False
    return vram_gib is not None or total is not None or nvidia or gpu_total_gib(uuid) is not None


def ready(model_root):
    from ..image_gen import image_pack
    return image_pack.ready(model_root, group='stems')


def install(model_root, engine_root, progress, cancelled):
    from ..image_gen import image_pack

    def check():
        if cancelled():
            raise InterruptedError('cancelled')

    def moved(value):
        if value.get('phase') == 'download' and value.get('total'):
            progress(min(1., value['done'] / value['total']))
    try:
        image_pack.install(model_root, moved, check, engine_root=engine_root, group='stems')
    except image_pack.PackError as error:
        raise StemsError('stems_download_failed', error.reason, known_reasons.exception_name(error)) from error


def separate(source, out_dir, *, server=None, cancelled=lambda: False, phase=lambda name, fraction=None: None):
    """Write dialogue.wav, music.wav and ambience.wav into out_dir; returns the worker's result.

    Raises Preempted when a video started, InterruptedError when cancelled, StemsError otherwise."""
    from ..comfy_bridge import installation
    root, machine = installation()
    if not ready(machine['model_root']):
        phase('downloading', 0.)
        install(machine['model_root'], root, lambda fraction: phase('downloading', fraction), cancelled)
    if cancelled():
        raise InterruptedError('cancelled')
    phase('separating')
    with ACTIVE.lock:
        ACTIVE.preempted = False
        ACTIVE.idle.clear()
    from ..tasks.activity import ACTIVITY
    try:
        # Listed while it splits; a video that starts stops it, so it never makes the GPU busy for others.
        with ACTIVITY.using('audio', task='stems', owner='stems', yields=True):
            from ..oom_guard import Waits, oom_guard
            return oom_guard('audio', lambda floor: _run(source, out_dir, server, cancelled, root, machine, floor), True,
                             server=server, label='stems', waits=Waits(
                                 'stems', device=machine.get('gpu_uuid'), stopped=lambda: cancelled() or ACTIVE.preempted,
                                 said=lambda waits: phase('waiting_card' if waits else 'separating'))
                             if machine.get('device_backend') != 'mps' else None)
    except InterruptedError:
        if ACTIVE.preempted and not cancelled():
            raise Preempted() from None
        raise
    except BlockingIOError:
        raise Preempted() from None
    finally:
        with ACTIVE.lock:
            ACTIVE.process = None
            ACTIVE.idle.set()


def _come(said):
    try:
        return said.read_text(encoding='ascii')
    except (OSError, ValueError):
        return None


def _run(source, out_dir, server, cancelled, root, machine, processor=None):
    """One run of the worker; `processor` (the second run, after a memory failure): what does not fit goes there."""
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
                owner.record(action='released', reason='stems_model')
            except resident_process.SessionRestarted:
                pass
            env.pop(resident_process.ENV, None)
        command = processes.module_command(
            'freevideo_engine.stems.worker', '--weights', image_pack.base(machine['model_root']) / WEIGHTS,
            '--source', source, '--out', out_dir, '--device', machine.get('device_backend', 'cuda'),
            *(('--limit-bytes', int(machine['vram_gib'] * 2**30)) if machine.get('vram_gib') else ()),
            *(('--processor',) if processor else ()))
        command[0] = machine['comfy_python']
        env['FREEVIDEO_RUNTIME_LOCK_FD'] = str(descriptor)
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            with ACTIVE.lock:
                if ACTIVE.preempted:
                    raise Preempted()
                process = processes.popen(command, env=env, stdin=subprocess.DEVNULL, stdout=output, stderr=errors,
                                          pass_fds=(descriptor,), supervise=True, start_new_session=True)
                ACTIVE.process = process
            clock, timed_out = slept.Awake(), False
            said = Path(out_dir) / PROGRESS
            come, since = None, 0.
            try:
                while process.poll() is None:
                    now, at = clock(), _come(said)
                    if at != come:
                        come, since = at, now
                    timed_out = now - since > WORKER_SECONDS
                    if cancelled() or timed_out:
                        break
                    time.sleep(POLL_SECONDS)
            finally:
                if process.poll() is None:
                    processes.stop(process, grace=5)
                process.wait()
                said.unlink(missing_ok=True)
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
                logging.warning('[FreeVideo] Separation worker failed (exit %s, %s): %s', process.returncode,
                                value.get('error') or 'no result', errors.read().decode('utf-8', 'replace'))
                code = value.get('error')
                raise StemsError('out_of_memory' if code == 'out_of_memory' else code if code == 'no_audio'
                                 else 'stems_failed', code if isinstance(code, str) else 'timeout' if timed_out else 'worker_exit',
                                 value.get('exception') or (None if timed_out or not process.returncode or code else 'exit code %d' % process.returncode))
            return value
