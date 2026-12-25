"""Keep ComfyUI process configuration out of managed engine children."""
import os
import shutil
from pathlib import Path
import sys


def with_private_compiler(root, env):
    """Without a system compiler, tools that build at run time (Triton) use the one FreeVideo installed."""
    private = Path(root) / 'tools' / 'gcc-bin' / 'gcc'
    if os.name != 'nt' and 'CC' not in env and private.exists() and not shutil.which('gcc', path=env.get('PATH')):
        env['CC'] = str(private)
    return env


EXECUTOR_DEVICE = 'FREEVIDEO_EXECUTOR_DEVICE'
POOL_CONTROL = 'FREEVIDEO_POOL_CONTROL'
# A generation that reached the control process itself: the multi-GPU queue is running and did not hand it to a card.
NOT_DISPATCHED = ('The multi-GPU queue did not hand this generation to a graphics card (pool_not_dispatched). '
                  'Restart FreeVideo; if it happens again, send a diagnostic report.')


def executor_device(environ=None):
    return (os.environ if environ is None else environ).get(EXECUTOR_DEVICE, '')


# In the control process of several cards: the card (gpu_pool.Device) its own work (pictures, the prompt model, music) uses
# while the person has left the installation's to other programs; None for the installation's. Set by tasks/engine_pool.
STAND_IN = None


def stand_in(environ=None):
    return STAND_IN if STAND_IN is not None and control_process(environ) else None


def show_only(env, device):
    env.update(CUDA_VISIBLE_DEVICES=device.uuid, CUDA_DEVICE_ORDER='PCI_BUS_ID')
    return env


def control_process(environ=None):
    env = os.environ if environ is None else environ
    return not executor_device(env) and env.get(POOL_CONTROL) == '1'


def drop_unwritable_ssl_keylog(env):
    """Python raises PermissionError in ssl.create_default_context() when SSLKEYLOGFILE cannot be opened,
    which stops ComfyUI's web server import. Drop the variable from the child's environment then.

    Returns the dropped path, or None when it was absent or usable.
    """
    path = env.get('SSLKEYLOGFILE')
    if not path:
        return None
    existed = os.path.exists(path)
    try:
        with open(path, 'ab'):
            pass
    except (OSError, ValueError):
        env.pop('SSLKEYLOGFILE', None)
        return path
    if not existed:
        try:
            os.remove(path)
        except OSError:
            pass
    return None


def configure_pages(environment):
    """FreeVideo's own page service on several cards: the control process of a worker per card (tasks/engine_pool.py,
    which reads the cards again and runs one card when they cannot). One card is left as it is."""
    from .gpu_pool import pool_enabled
    if executor_device(environment) or not pool_enabled(environment):
        return environment
    return dict(environment, FREEVIDEO_POOL_CONTROL='1', FREEVIDEO_BACKGROUND_COMPILE='off',
                FREEVIDEO_PROMPT_PRESTART='off')


def native_allocator(env):
    """``env`` with CUDA's native caching allocator where ComfyUI had chosen the asynchronous one.

    ComfyUI turns ``backend:cudaMallocAsync`` on in its own process and every child inherits it. The video worker
    names its allocator itself; the picture and prompt workers take this one, so their card memory is counted by the
    allocator their placement plans were measured with."""
    selected = env.get('PYTORCH_ALLOC_CONF', env.get('PYTORCH_CUDA_ALLOC_CONF'))
    if not selected or 'cudaMallocAsync' not in selected:
        return env
    options = ['backend:native' if option.strip() == 'backend:cudaMallocAsync' else option
               for option in selected.split(',')]
    if 'backend:native' not in options:
        options.insert(0, 'backend:native')
    value = ','.join(option for option in options if 'cudaMallocAsync' not in option)
    env.update(PYTORCH_ALLOC_CONF=value, PYTORCH_CUDA_ALLOC_CONF=value)
    return env


def isolated_environment(root, source, environ=None):
    """Remove inherited Python/package targets only in the engine's child."""
    from .proxy import inherited
    from .download_settings import read
    env = inherited(environ)
    proxy_mode = read(Path(root) / 'download-settings.json')['proxy_mode']
    prefixes = [env.get(name) for name in ('VIRTUAL_ENV', 'CONDA_PREFIX')]
    prefixes.append(sys.prefix)
    # Do not remove /usr/bin when Comfy itself uses a system interpreter.
    prefixes = [Path(p).resolve() for p in prefixes if p and Path(p).resolve() not in
                (Path('/usr'), Path('/usr/local'), Path('/'))]
    for name in ('PATH', 'LD_LIBRARY_PATH'):
        if name not in env:
            continue
        kept = []
        for entry in env[name].split(os.pathsep):
            if not entry:
                continue
            path = Path(entry).resolve()
            if not any(path == prefix or prefix in path.parents for prefix in prefixes):
                kept.append(entry)
        env[name] = os.pathsep.join(kept)
    for name in list(env):
        if (name.startswith(('PYTHON', 'CONDA_', 'UV_', 'PIP_')) and name != 'PIP_PROXY' or name == 'VIRTUAL_ENV'
                or name.startswith('FREEVIDEO_BOOTSTRAP_') or name in
                ('FREEVIDEO_PYTHON', 'FREEVIDEO_FORCE_BOOTSTRAP', 'FREEVIDEO_RUNTIME_LOCK_FD',
                 'FREEVIDEO_RUNTIME_LOCK_HANDLE', 'FREEVIDEO_NETWORK_RUN')):
            env.pop(name, None)
    if sys.platform != 'darwin':
        # Another program's compiler and torch settings are its own: FreeVideo sets what it needs itself.
        from .triton_compat import without_foreign_settings
        env = without_foreign_settings(env)
    other = stand_in(environ)
    # A CUDA_VISIBLE_DEVICES that hides every card would only stop FreeVideo; one that chooses cards stays.
    from .cuda_visible import repair
    repair(env)
    if other is not None:
        show_only(env, other)
    env.update(FREEVIDEO_HOME=str(root), FREEVIDEO_PROXY_MODE=proxy_mode, PYTHONPATH=str(source), PYTHONNOUSERSITE='1',
               PYTHONUTF8='1', PYTHONIOENCODING='utf-8', NO_COLOR='1', FREEVIDEO_UI_EVENTS='1')
    with_private_compiler(root, env)
    from .triton_compat import environment, temporary_environment
    # Pruning sys.prefix above also prunes the frozen launcher's static curl.
    # Restore its fallback for managed Python after isolating Python packages.
    from .linux_bundle import child_environment
    env = child_environment(env)
    if sys.platform == 'darwin':
        return temporary_environment(root, env)
    # Every kind of worker (video, picture, prompt, music, dubbing) compiles into FreeVideo's own folders.
    return environment(root, env)
