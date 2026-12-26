"""The cache keys torch.compile needs, computed ahead."""
import threading


def prefetch_compiler_keys():
    """Hash the installed torch and Triton sources while models load.

    The first torch.compile in a process hashes every installed torch source
    file into its cache key; on Windows with real-time scanning that took
    7-26 s. torch caches the value per process and can compute it ahead; the
    keys themselves are unchanged. Asked again in the same process it does
    nothing, so whatever a process does first may start it.

    torch's compiler is imported here and not in the thread: two threads that
    import it at the same moment can each get a half-imported module, and the
    video fails with an ImportError. The video needs that import anyway."""
    try:
        from .triton_compat import activate
        activate()
        from torch._inductor import codecache
    except Exception:
        return None         # The first compile computes them as before, and says what is wrong.
    keys = [key for key in (getattr(codecache, 'torch_key', None), getattr(codecache, 'triton_key', None)) if callable(key)]

    def work():
        for key in keys:
            try:
                getattr(key, 'prefetch', key)()
            except Exception:
                pass  # The first compile computes it as before.
    thread = threading.Thread(target=work, name='freevideo-compiler-keys', daemon=True)
    thread.start()
    return thread
