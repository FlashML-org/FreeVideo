"""What FreeVideo does quietly once its page service has started, before anyone asks for a video: compile the kernels an
update or a new driver left to compile, and compile the modules that later starts load. Work that is asked for stops the
first at once (steward.py) and the second within a moment (source_bytecode.py). No model file is read here: the page asks
for that once it can be used, and then one thing is done after the other (video_warm.py)."""
import logging
import os
import subprocess
import threading
import time

from . import comfy_bridge
from .base_model import none_installed

# When what others took the place of is deleted.
WEIGHTS_DELAY = 600.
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


def sage_repair():
    """Try again to install the optional SageAttention that setup left out; see sage_repair.py. Music and sound separation
    count as work here: they need the card that its check takes."""
    from . import sage_repair as sage
    from .tasks.activity import ACTIVITY
    root, machine = comfy_bridge.installation()
    source = comfy_bridge.source_root()
    return sage.begin(root, machine, cwd=str(source), busy=lambda: ACTIVITY.busy(yielding=True), environment=lambda: dict(
        comfy_bridge.engine_environment(root, source), FREEVIDEO_HOME=str(root), PYTHONPATH=str(source)))


def say_whose_weights():
    from . import other_installations
    root = comfy_bridge.installation()[0]
    for one in {str(root), *other_installations.opened()}:
        other_installations.say_used(one)


def tidy_settings():
    from . import accel_sets
    accel_sets.tidy(comfy_bridge.installation()[0])


def begin():
    """Start each. All are optional: without an engine yet, or when it cannot start, the first request does the work."""
    for work in (say_whose_weights, tidy_settings, background_compile, sage_repair):
        try:
            work()
        except (ImportError, OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError,
                subprocess.SubprocessError) as error:
            logging.info('[FreeVideo] %s not started: %s', work.__name__, type(error).__name__)


def compiled_modules(wait=None):
    """Compile, once for the starts after this one, FreeVideo's own modules (source_bytecode.py) and, when the engine is there,
    the libraries a video loads (engine_bytecode.py). Without it each process compiles them again, as before."""
    from . import engine_bytecode, source_bytecode
    wait = wait or threading.Event().wait
    failures = (ImportError, OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError)
    try:
        source_bytecode.compile_when_quiet(comfy_bridge.source_root(), busy)
    except failures as error:
        logging.info('[FreeVideo] Modules not compiled: %s', type(error).__name__)
    while not video_ready():
        wait(INSTALL_POLL)
    try:
        root, machine = comfy_bridge.installation()
        source = comfy_bridge.source_root()
        engine_bytecode.compile_when_quiet(root, machine['python'], busy, cwd=str(source), environment=lambda: dict(
            comfy_bridge.engine_environment(root, source), FREEVIDEO_HOME=str(root), PYTHONPATH=str(source)))
    except failures as error:
        logging.info('[FreeVideo] Libraries not compiled: %s', type(error).__name__)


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
    session's compile, and COMPILE.start does nothing.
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


def tidy_models(wait=time.sleep):
    """Delete the weights that others took the place of, and go on with what a person asked to delete."""
    from . import disk_others, model_shelf
    wait(WEIGHTS_DELAY)
    try:
        root = comfy_bridge.installation()[0]
        model_shelf.tidy(root)
        model_shelf.go_on(root)

        def stand_aside():
            while busy():
                wait(5.)
        stand_aside()
        disk_others.tidy_copies(root)
        model_shelf.tidy_decoder(root, stand_aside)
    except (ImportError, OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError) as error:
        logging.info('[FreeVideo] Earlier weights not deleted: %s', type(error).__name__)


async def started(app):
    # Reading what is owed takes a moment on a slow disk: never on the page's own thread.
    threading.Thread(target=follow, name='FreeVideo startup work', daemon=True).start()
    threading.Thread(target=tidy_models, name='FreeVideo model files', daemon=True).start()
    threading.Thread(target=compiled_modules, name='FreeVideo compiled modules', daemon=True).start()
