"""Windows Unicode compatibility for compiler configuration and kernel loading."""
from functools import wraps
import os
from pathlib import Path


TEMP_KEYS = ('TMPDIR', 'TEMP', 'TMP')
TEMP_ROOT_ENV = 'FREEVIDEO_COMPILER_TEMP_ROOT'


def temp_root(environ=None):
    """The managed compiler temporary folder, or None for caller/system folders."""
    from . import runtime_alias
    if not runtime_alias._backend.windows():
        return None
    env = os.environ if environ is None else environ
    root = env.get(TEMP_ROOT_ENV)
    return root if root and all(env.get(key) == root for key in TEMP_KEYS) else None


def _writable_temporary(path):
    import tempfile
    from .long_paths import io_path
    # dir= avoids consulting or caching the parent's default temporary folder.
    with tempfile.TemporaryFile(prefix='freevideo-temp-check-', dir=io_path(path)) as stream:
        stream.write(b'ok')
        stream.flush()


def _usable_folder(path):
    # Nothing is created or written to a folder that is only being looked at.
    return os.path.isdir(path) and os.access(path, os.W_OK)


def _unsafe_temporary(environ):
    from . import runtime_alias
    explicit = [os.path.abspath(environ[key]) for key in TEMP_KEYS if environ.get(key)]
    # Native compilers can prefer TMP over TEMP, unlike Python's TMPDIR first.
    if any(not runtime_alias._backend.ansi_path(path) for path in explicit):
        return True
    for path in explicit:
        if _usable_folder(path):
            return False  # a folder that is there and writable stays exactly as it is
    # Python's Windows fallbacks, after unusable or missing explicit choices.
    profile = environ.get('USERPROFILE') or os.path.expanduser('~')
    candidates = [os.path.join(profile, 'AppData', 'Local', 'Temp'),
                  os.path.join(environ.get('SYSTEMROOT', r'C:\Windows'), 'Temp'),
                  r'c:\temp', r'c:\tmp', r'\temp', r'\tmp', os.curdir]
    for path in candidates:
        path = os.path.abspath(path)
        if not runtime_alias._backend.ansi_path(path):
            return True
        if _usable_folder(path):
            return False
    return False


def _clean_temporary(path):
    """Remove day-old children of this dedicated folder, without following links."""
    import shutil
    import time
    cutoff = time.time() - 86400
    for child in path.iterdir():
        try:
            if child.lstat().st_mtime >= cutoff:
                continue
            if child.is_symlink():
                child.unlink()
            elif child.is_junction():
                child.rmdir()
            elif child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
        except OSError:
            pass  # A compiler may still hold it; try again on the next start.


def temporary_environment(root, environ):
    """Keep spellable temporary choices; otherwise use this installation's tmp."""
    import logging
    from . import launch_view, runtime_alias
    from .long_paths import io_path, path_chars, plain
    if not runtime_alias._backend.windows():
        return environ
    try:
        # A spellable folder that is there stays as it is, whoever chose it (also another installation's);
        # a managed one that has been removed is made again, for compilers that read TMP directly.
        managed = temp_root(environ)
        if not _unsafe_temporary(environ) and not (managed and not os.path.isdir(managed)):
            return environ
        # Keep the lexical short spelling: resolve() would undo the junction.
        root = Path(os.path.abspath(plain(root)))
        view = launch_view.current(environ) or launch_view.current() or launch_view.for_engine(root)
        temporary = Path(launch_view.value(root, view)) / 'tmp'
        if not runtime_alias._backend.ansi_path(temporary):
            raise OSError('installation temporary path cannot be represented by the system code page')
        if path_chars(temporary) > 200:
            raise OSError('installation temporary path exceeds 200 characters')
        folder = io_path(temporary)
        folder.mkdir(parents=True, exist_ok=True)
        if folder.is_symlink() or folder.is_junction():
            raise OSError('installation temporary folder is a link')
        _writable_temporary(temporary)
        _clean_temporary(folder)
        return dict(environ, **{key: str(temporary) for key in (*TEMP_KEYS, TEMP_ROOT_ENV)})
    except Exception as error:  # A temporary folder choice never blocks the engine from starting.
        logging.warning('[FreeVideo] Compiler temporary folder unchanged: %s',
                        str(error).replace('\r', ' ').replace('\n', ' '))
        return environ


def own_temporary_environment(root=None):
    """Apply before third-party imports and invalidate an already cached tempdir."""
    from . import runtime_alias
    if not runtime_alias._backend.windows():
        return
    import logging
    import tempfile
    try:
        from .system import install_root
        env = temporary_environment(root if root is not None else install_root(), os.environ)
        if env is not os.environ:
            os.environ.update(env)
            tempfile.tempdir = None
        elif tempfile.tempdir and not runtime_alias._backend.ansi_path(tempfile.tempdir):
            tempfile.tempdir = None  # a cached folder the system code page cannot spell is looked up again
    except Exception as error:  # A temporary folder choice never blocks the engine from starting.
        logging.warning('[FreeVideo] Compiler temporary folder unchanged: %s',
                        str(error).replace('\r', ' ').replace('\n', ' '))


COMPILER_ENVIRONMENT_KEYS = (
    'TRITON_CACHE_DIR', 'TORCHINDUCTOR_CACHE_DIR', 'CUDA_CACHE_PATH',
    'CUDA_CACHE_MAXSIZE', 'TORCHINDUCTOR_USE_STATIC_CUDA_LAUNCHER',
)
# The driver's JIT cache limit; 4 GiB is the most it accepts. RTX 50 kernels
# ship as capsule-Mercury cubins, and a Windows driver (616.92) finalized
# them again on first load and kept the result in CUDA_CACHE_PATH, entries up
# to 58 MiB (10 MiB in all on Linux). At the default 1 GiB the cache filled,
# the driver evicted entries, and finalizing one again stalled encoding, the
# first step, the latent upscale or decoding for about 10 s, at random.
CUDA_CACHE_MAXSIZE = str(4 << 30)


# Variables of the computer that change how kernels are compiled, kept or run. Another program may set them for
# itself (#1582: a TORCHINDUCTOR_CACHE_DIR of another program; its folder then held a kernel the driver refused).
# FreeVideo's processes start without them; what it needs it sets itself afterwards. Which cards are used
# (CUDA_VISIBLE_DEVICES, CUDA_DEVICE_ORDER) and where torch keeps downloads (TORCH_HOME) stay the user's; the memory
# allocator is chosen by ComfyUI and by each worker (native_allocator), and no kernel depends on it.
FOREIGN_PREFIXES = ('TORCHINDUCTOR_', 'INDUCTOR_', 'AOT_INDUCTOR_', 'AOTINDUCTOR_', 'TORCHDYNAMO_', 'TORCH_', 'PYTORCH_',
                    'TRITON_', 'CUDA_CACHE_')
FOREIGN_NAMES = frozenset(('CUDA_LAUNCH_BLOCKING', 'CUDA_FORCE_PTX_JIT', 'CUDA_DISABLE_PTX_JIT', 'CUDA_MODULE_LOADING',
                           'NVIDIA_TF32_OVERRIDE', 'CUBLAS_WORKSPACE_CONFIG', 'PTXAS_OPTIONS', 'DISABLE_PTXAS_OPT', 'USE_IR_LOC',
                           'CUTLASS_EPILOGUE_FUSION', 'ENABLE_PERSISTENT_TMA_MATMUL', 'ENABLE_TEMPLATE_TMA_STORE',
                           'ENABLE_TMA_LOAD_FOR_TEMPLATE_EPILOGUE'))
FOREIGN_KEPT = frozenset(('TORCH_HOME', 'PYTORCH_ALLOC_CONF', 'PYTORCH_CUDA_ALLOC_CONF'))
# torch 2.13 asks the driver's management library (NVML) how to share expandable card memory with other processes,
# before the first allocation; where that library does not start, every video and picture ended there although the card
# itself worked. FreeVideo shares no card memory between processes, and with sharing off torch does not ask. (The
# expandable_segments_handle_type:posix_fd that torch's own message suggests is not a setting its parser knows.)
CARD_MEMORY_SHARING = 'TORCH_CUDA_EXPANDABLE_SEGMENTS_IPC'
CACHE_ENV = 'FREEVIDEO_COMPILER_CACHE'  # another folder for FreeVideo's compiled kernels (the offline package, measurements)
RENEWED = 'renewed.json'
GOING = 'going-'
LEFT_OUT_ENV = 'FREEVIDEO_SETTINGS_LEFT_OUT'  # the names FreeVideo's processes started without, for the check and the report


def foreign_settings(environ):
    """The names in ``environ`` that would change how kernels are compiled (Windows spells names in capitals)."""
    return sorted(name for name, value in environ.items() if value and name.upper() not in FOREIGN_KEPT
                  and (name.upper().startswith(FOREIGN_PREFIXES) or name.upper() in FOREIGN_NAMES))


def without_foreign_settings(environ):
    """``environ`` without them; their names (never their values) go along in LEFT_OUT_ENV."""
    found = foreign_settings(environ)
    env = {name: value for name, value in environ.items() if name not in found}
    names = settings_left_out(environ)
    env[LEFT_OUT_ENV] = ','.join(names)
    if names and LEFT_OUT_ENV not in environ and tuple(names) not in _TOLD:
        import logging
        _TOLD.add(tuple(names))
        logging.getLogger(__name__).warning('Set on this computer for other programs, not used by FreeVideo: %s', ', '.join(names))
    return env


_TOLD = set()


def settings_left_out(environ=None):
    """The names left out for FreeVideo's processes. One of those processes carries them along; what it has set under
    such names since then is FreeVideo's own."""
    environ = os.environ if environ is None else environ
    if LEFT_OUT_ENV in environ:
        return [name for name in environ[LEFT_OUT_ENV].split(',') if name]
    return foreign_settings(environ)


def cache_folder(root, environ=None):
    chosen = (os.environ if environ is None else environ).get(CACHE_ENV)
    return Path(chosen) if chosen else Path(root) / 'kernel-cache'


def _renewals(cache):
    import json
    from .long_paths import io_path
    try:
        count = json.loads(io_path(cache / RENEWED).read_text(encoding='utf-8')).get('count')
    except (OSError, ValueError, AttributeError):
        return 0
    return count if type(count) is int and count > 0 else 0


def renew(root, reason, environ=None):
    """From the next process on, compiled kernels go to a new folder: one in the present folder could not be used.

    The present folder may be in use, so it is left where it is and removed later (discard_replaced). Returns the
    folder's number, or None when it could not be written."""
    import json
    import time
    from .long_paths import io_path
    cache = io_path(cache_folder(root, environ))
    count = _renewals(cache) + 1
    try:
        cache.mkdir(parents=True, exist_ok=True)
        temporary = cache / (RENEWED + '.tmp')
        temporary.write_text(json.dumps(dict(count=count, at=int(time.time()), reason=str(reason)[:300])), encoding='utf-8')
        os.replace(temporary, cache / RENEWED)
    except OSError:
        return None
    return count


def renew_for_retry(engine_env):
    """A kernel of the present folder could not be used: this request, in a fresh worker, and later ones compile into
    a clean one. A decode that met it has renewed the folder already (decode.kernel_failure). Changes engine_env."""
    from .paths import data_root
    from .resident_process import ENV as RESIDENT
    root = data_root()
    clean = environment(root, engine_env)
    if clean['TORCHINDUCTOR_CACHE_DIR'] == engine_env.get('TORCHINDUCTOR_CACHE_DIR'):
        renew(root, 'a video worker could not use a compiled kernel', engine_env)
        clean = environment(root, engine_env)
    engine_env.update(clean)
    engine_env.pop(RESIDENT, None)


def discard_replaced(root, environ=None):
    """Remove compiled kernels of folders replaced by renew(); a file still in use stays for the next time."""
    import shutil
    from .long_paths import io_path
    cache = io_path(cache_folder(root, environ))
    count = _renewals(cache)
    for number in range(max(0, count - 8), count):
        suffix = f'-{number}' if number else ''
        for name in ('triton', 'inductor'):
            folder = cache / (name + suffix)
            if folder.is_dir() and not folder.is_symlink():
                shutil.rmtree(folder, ignore_errors=True)


KERNELS_KEPT = 1 << 30          # one installation's kernels take 0.1 to 0.2 GB; each update of PyTorch or the driver adds as many


def limit_kernels(root, environ=None, most=KERNELS_KEPT):
    """Remove the kernels compiled longest ago once they take more than `most`, down to three quarters of it. Called before
    anything compiles. A kernel is one folder and goes as a whole, renamed first: half of one is an error, none is compiled
    again. Returns the bytes freed."""
    import shutil
    from .long_paths import io_path
    cache = io_path(cache_folder(root, environ))
    count = _renewals(cache)
    folder = cache / ('triton' + (f'-{count}' if count else ''))
    found = []
    try:
        if folder.is_symlink():
            return 0
        for one in os.scandir(folder):
            if one.name.startswith(GOING):
                shutil.rmtree(one.path, ignore_errors=True)
            elif one.is_dir(follow_symlinks=False):
                found.append((one.stat(follow_symlinks=False).st_mtime, one.path,
                              sum(file.stat(follow_symlinks=False).st_size for file in os.scandir(one.path))))
    except OSError:
        return 0
    held, freed = sum(size for _, _, size in found), 0
    if held <= most:
        return 0
    for _, path, size in sorted(found):
        if held - freed <= most * 3 // 4:
            break
        going = folder / (GOING + os.path.basename(path))
        try:
            os.rename(path, going)
        except OSError:         # Windows, a kernel in use
            continue
        shutil.rmtree(going, ignore_errors=True)
        freed += size
    return freed


def environment(root, environ):
    """Configure child compilers before imports, including encoder prewarming.

    The three caches are FreeVideo's own, whatever the variables of the computer say: generation and background
    precompiling share them, and another program's folder can hold kernels that do not load here (#1582).
    """
    env = dict(temporary_environment(root, environ))
    cache = cache_folder(root, env)
    count = _renewals(cache)
    suffix = f'-{count}' if count else ''
    env.update(TRITON_CACHE_DIR=str(cache / ('triton' + suffix)),
               TORCHINDUCTOR_CACHE_DIR=str(cache / ('inductor' + suffix)),
               CUDA_CACHE_PATH=str(Path(root) / 'kernel-cache' / 'cuda'))   # the driver's own, never replaced
    if not env.get('CUDA_CACHE_MAXSIZE'):
        env['CUDA_CACHE_MAXSIZE'] = CUDA_CACHE_MAXSIZE
    env[CARD_MEMORY_SHARING] = '0'
    if os.name == 'nt' and any(not os.path.abspath(env[key]).isascii()
                              for key in ('TRITON_CACHE_DIR', 'TORCHINDUCTOR_CACHE_DIR')):
        # The static launcher passes a UTF-8 narrow filename to cuModuleLoad.
        # Triton's normal launcher loads the same cubin bytes with
        # cuModuleLoadData, avoiding Windows filename encoding at that boundary.
        # Keep explicit caller choices and leave torch.compile enabled.
        env.setdefault('TORCHINDUCTOR_USE_STATIC_CUDA_LAUNCHER', '0')
    return env


def activate():
    """Give Triton its settings as they are where the native getenv binding cannot.

    triton-windows 3.7.1.post27 exposes narrow CRT getenv strings through a
    UTF-8 pybind return value. A Chinese TRITON_CACHE_DIR on a GBK Windows
    installation fails before a kernel can compile. Where the code page has no
    such letters there is no error: each is a question mark, and the folder of
    that name cannot be made. Python's Windows environment mapping preserves
    the original Unicode value, so a value with such letters is taken there.
    """
    if os.name != 'nt':
        return
    from triton import knobs
    native_getenv = knobs.getenv
    if getattr(native_getenv, '_freevideo_unicode_env', False):
        return

    @wraps(native_getenv)
    def unicode_getenv(key, *args, **kwargs):
        value = os.environ.get(key)
        return native_getenv(key, *args, **kwargs) if value is None or value.isascii() else value

    unicode_getenv._freevideo_unicode_env = True
    knobs.getenv = unicode_getenv
