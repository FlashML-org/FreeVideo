"""What FreeVideo does quietly once its page service has started, before anyone asks for a video: compile the kernels an
update or a new driver left to compile, and read the first request's model files into the system's file cache. Work that
is asked for stops both at once (steward.py)."""
from contextlib import suppress
import logging
import os
import subprocess
import threading
import time

from . import comfy_bridge
from .base_model import none_installed

PREFETCH_DELAY = 15.
# When it is first looked whether one of two models' whole weight files can go, and how often after that.
WEIGHTS_DELAY, WEIGHTS_AGAIN = 600., 6 * 3600.
# How often a page that opened before its engine looks whether a video model is installed.
INSTALL_POLL = 15.


def busy():
    """Whether anything is using the GPU."""
    from .tasks.activity import ACTIVITY
    return ACTIVITY.busy()


def background_compile():
    """Compile recent request shapes once this session is idle; see background_compile.py."""
    from .background_compile import COMPILE, OWED_DELAY, START_DELAY, compile_owed
    from .tasks import engine_pool
    if engine_pool.wanted():
        return False   # several cards: not compiled in the background, as before
    if os.environ.get('FREEVIDEO_BACKGROUND_COMPILE', 'auto').lower() in ('0', 'off', 'false'):
        return False
    root, machine = comfy_bridge.installation()
    if machine.get('device_backend') == 'mps' or machine.get('gpu_vendor') == 'amd' or none_installed(machine):
        return False
    source = comfy_bridge.source_root()
    environment = comfy_bridge.engine_environment(root, source)
    # This process's own GPU use is not another program's (background_room).
    environment.update(FREEVIDEO_HOME=str(root), PYTHONPATH=str(source), FREEVIDEO_BACKGROUND_OWNER=str(os.getpid()))
    return COMPILE.start([machine['python'], '-B', '-m', 'freevideo_engine.precompile',
                          '--config', str(root / 'machine.json'), '--background'],
                         environment=environment, cwd=str(source), log=root / 'precompile.log',
                         lock=environment.get('FREEVIDEO_LOCK_PATH') or root / 'engine.lock', busy=busy,
                         delay=OWED_DELAY if compile_owed(root) else START_DELAY)


def prefetch():
    """Read what the first request reads into the OS file cache, as far as free memory goes. A request cancels it
    through the same stop as the idle read."""
    from . import usage_habit
    from .encoder_prewarm import IDLE, startup_files
    root, machine = comfy_bridge.installation()
    habit = usage_habit.load()
    files = [item for item in startup_files(machine, usage_habit.dominant(habit['recent'] if habit else None))
             if item.is_file()]
    return bool(files) and IDLE.schedule(files, root / 'startup-prewarm.json', busy=busy, purpose='startup',
                                         delay=PREFETCH_DELAY)


def sage_repair():
    """Try again to install the optional SageAttention that setup left out; see sage_repair.py. Music and sound separation
    count as work here: they need the card that its check takes."""
    from . import sage_repair as sage
    from .tasks.activity import ACTIVITY
    root, machine = comfy_bridge.installation()
    source = comfy_bridge.source_root()
    return sage.begin(root, machine, cwd=str(source), busy=lambda: ACTIVITY.busy(yielding=True), environment=lambda: dict(
        comfy_bridge.engine_environment(root, source), FREEVIDEO_HOME=str(root), PYTHONPATH=str(source)))


def one_copy_of_weights(wait=time.sleep, active=lambda: True):
    """Leave out the whole weight files that a base and small ones stand for (shared_weights), once that is due: minutes of
    reading, only while nothing is asked for, and ended by a request; a later look begins again. Once all is read, an idle
    engine lets go of its models: it would look for the whole files at the next video."""
    from . import processes, shared_weights
    from .tasks.engine_executor import release_idle

    def answer(process):
        for line in process.stdout:
            if '"ready"' in line:
                try:
                    said = {} if busy() else release_idle('weights')
                    # Only these two mean that none has them: a card's process that did not answer may.
                    gone = said.get('released') is True or said.get('reason') == 'nothing_held'
                except Exception:
                    logging.warning('[FreeVideo] The models were not let go of', exc_info=True)
                    gone = False
                with suppress(OSError, ValueError):
                    process.stdin.write('go\n' if gone else 'no\n')
                    process.stdin.flush()
    wait(WEIGHTS_DELAY)
    while active():
        try:
            root, machine = comfy_bridge.installation()
            found = None if busy() else shared_weights.due(root)
            if found:
                source = comfy_bridge.source_root()
                process = processes.popen(
                    processes.module_command('freevideo_engine.shared_weights', '--root', root, 'collect', *found, python=machine['python'], source=source),
                    env=dict(os.environ, CUDA_VISIBLE_DEVICES='', HIP_VISIBLE_DEVICES='', PYTHONUTF8='1', PYTHONIOENCODING='utf-8'),
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding='utf-8', errors='replace',
                    start_new_session=True, supervise=True)
                threading.Thread(target=answer, args=(process,), name='FreeVideo weights answer', daemon=True).start()
                while process.poll() is None:
                    if busy() or not active():
                        processes.stop(process, grace=0)
                        break
                    wait(1.)
                else:
                    logging.info('[FreeVideo] One copy of the weights: %s', process.returncode)
                    return      # done, or something is in the way that another look, minutes of reading, would find again
        except (ImportError, OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError) as error:
            logging.info('[FreeVideo] One copy of the weights not made: %s', type(error).__name__)
        wait(WEIGHTS_AGAIN)


def say_whose_weights():
    from . import shared_weights
    root = comfy_bridge.installation()[0]
    for one in {str(root), *shared_weights.opened()}:
        shared_weights.say_used(one)


def begin():
    """Start each. All are optional: without an engine yet, or when it cannot start, the first request does the work."""
    for work in (say_whose_weights, prefetch, background_compile, sage_repair):
        try:
            work()
        except (ImportError, OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError) as error:
            logging.info('[FreeVideo] %s not started: %s', work.__name__, type(error).__name__)


def video_ready():
    """Whether this installation can make a video: its engine and a video model are there."""
    try:
        return not none_installed(comfy_bridge.installation()[1])
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError):
        return False


def follow(wait=None):
    """Begin, and on a new installation compile once more when it can make a video.

    There the page opens before the engine and the video model are installed, so begin() finds nothing to compile
    with, and the first video would compile all its kernels itself. A video already asked for by then closed the
    session's compile, and COMPILE.start does nothing. The files need no reading ahead: they were just written.
    """
    ready = video_ready()
    begin()
    if ready:
        return
    wait = wait or threading.Event().wait
    while not video_ready():
        wait(INSTALL_POLL)
    try:
        background_compile()
    except (ImportError, OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError) as error:
        logging.info('[FreeVideo] background_compile not started: %s', type(error).__name__)


async def started(app):
    # Reading what is owed takes a moment on a slow disk: never on the page's own thread.
    threading.Thread(target=follow, name='FreeVideo startup work', daemon=True).start()
    threading.Thread(target=one_copy_of_weights, name='FreeVideo weights', daemon=True).start()
