"""A kernel that could not be compiled, or whose compiled file the driver refused to load.

It says nothing about the card or the video: the same work runs without compiling, or after compiling again into a
clean folder. Out of memory, a lost card and a computer that refuses modules built on it have their own ways.
"""
from .log_tail import said

WORDS = ('backendcompilerfailed', 'kernel image is invalid', 'no kernel image is available', 'torch._inductor.exc.')
# A kernel that ran and went wrong, or a card that is gone: the CUDA context is lost with it.
OTHER = ('out of memory', 'device lost', 'unspecified launch failure', 'unknown error', 'illegal memory access',
         'illegal address', 'illegal instruction', 'misaligned', 'device-side assert', 'invalid program counter',
         'hardware stack error', 'uncorrectable ecc')
MODULES = ('torch._dynamo', 'torch._inductor', 'triton')


def text_says_so(text):
    text = str(text).lower()
    return any(word in text for word in WORDS) and not any(word in text for word in OTHER)


def compile_failed(error):
    """Whether ``error`` came from compiling a kernel or loading one that was compiled."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        text = f'{type(error).__name__}: {said(error)}'
        if isinstance(error, (MemoryError, KeyboardInterrupt)) or any(word in text.lower() for word in OTHER):
            return False
        if type(error).__module__.startswith(MODULES) or text_says_so(text):
            return True
        frame = error.__traceback__
        while frame is not None:
            if str(frame.tb_frame.f_globals.get('__name__', '')).startswith(('torch._inductor', 'triton')):
                return True
            frame = frame.tb_next
        error = error.__cause__ or error.__context__
    return False


def clean_next_time(error, reason):
    """Later processes compile into a clean folder; on a computer that refuses modules built on it that would not help,
    and they build nothing."""
    from .local_build import record, refusal
    if refusal(error):
        record(error)
    else:
        from .paths import data_root
        from .triton_compat import renew
        renew(data_root(), reason)
