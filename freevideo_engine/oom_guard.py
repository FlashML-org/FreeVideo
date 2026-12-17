"""One more try after a memory failure: the card is given over to this work and the work runs again once, with its floor.

    oom_guard(kind, run, floor)     run(setting) is called with None first; when it fails for want of memory and
                                    the failure is recognised, everything on the card that is not this work's is
                                    let go, the free memory is read again, and run(floor) is called once

Nothing here changes a run that does not fail: the first call is made exactly as before. A recovered failure is
recorded (recovered()), a failure that the floor does not cure goes on to the caller as it was raised.
"""
import json
import logging
import threading
import time

_LOG = logging.getLogger(__name__)
CODES = ('out_of_memory', 'upscale_memory', 'interp_memory', 'gpu_oom', 'ram_pressure')
KEPT = 20
_LOCK = threading.Lock()
_RECOVERED = []
STREAM = False   # set by the engine child, where stdout is the event stream; elsewhere the log carries it
_WARNED = []


def is_oom(error):
    """Whether this failure is one of memory, by its type, its service code, or the kernel's count of memory kills for a worker that left."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, MemoryError) or type(error).__name__ == 'OutOfMemoryError':
            return True
        if getattr(error, 'code', None) in CODES or str(error) in CODES or getattr(error, 'oom_killed', False):
            return True
        if type(error).__name__ in ('MusicError', 'StemsError', 'DubbingError') and \
                getattr(error, 'reason', None) in CODES:
            return True
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return False


def recovered():
    """The recovered failures of this process, newest last: what the diagnostic report lists as oom_recovered."""
    with _LOCK:
        return [dict(row) for row in _RECOVERED]


def _note(**row):
    row = dict(event='oom_recovered', at=round(time.time(), 1), **row)
    with _LOCK:
        _RECOVERED.append(row)
        del _RECOVERED[:-KEPT]
    if STREAM:
        print(json.dumps(row), flush=True)
    else:
        _LOG.info('oom_recovered %s', json.dumps(row))
    return row


def free_memory():
    """(free card bytes, free host bytes), each None when it cannot be read; read again after the card was freed."""
    card = host = None
    try:
        import sys
        torch = sys.modules.get('torch')
        if torch is not None and torch.cuda.is_available():
            torch.cuda.empty_cache()
            card = int(torch.cuda.mem_get_info()[0])
    except Exception:
        pass
    try:
        import psutil
        host = int(psutil.virtual_memory().available)
    except Exception:
        pass
    return card, host


def record(kind, label, first_error, **numbers):
    """Record a recovery for a caller that has its own loop (the prompt model) rather than a function to call again."""
    card, host = free_memory()
    return _note(kind=kind, label=label, first_error=first_error, free_card_bytes=card, free_host_bytes=host, **numbers)


def oom_guard(kind, run, floor, *, server=None, steward=None, recognise=is_oom, label=None):
    """Call run(None); after a recognised memory failure free the card for this work and call run(floor) once.

    ``kind`` is a steward kind (video, image, vlm, audio, upscale). A second failure is raised as it came, with the
    first one as its context, so the caller's own error handling and report see what they always saw."""
    try:
        return run(None)
    except BaseException as error:
        if isinstance(error, (KeyboardInterrupt, SystemExit)) or not recognise(error):
            raise
        first = error
    if steward is None:
        try:
            from .steward import STEWARD as steward
        except ImportError:   # the 0.6 line has no steward; the caller frees what it can itself
            steward = None
    started = time.perf_counter()
    try:
        if steward is not None:
            steward.give_card(kind, server=server)
    except BlockingIOError:
        raise first   # a video holds the card now; the caller waits as it always did
    except Exception:
        _LOG.exception('Freeing the card before the memory retry failed')
    card, host = free_memory()
    _LOG.warning('%s ran out of memory (%s); running again with its floor', label or kind, type(first).__name__)
    try:
        result = run(floor)
    except BaseException as second:
        if isinstance(second, (KeyboardInterrupt, SystemExit)):
            raise
        raise second from first
    _note(kind=kind, label=label or kind, first_error=type(first).__name__, free_card_bytes=card,
          free_host_bytes=host, seconds=round(time.perf_counter() - started, 1))
    return result


def foreground_busy():
    """True while any task that is not a background use (music and stems that yield do not count) holds the GPU.

    Background warm-ups ask this before they put a model back on the card, so a task that was just rescued from
    running out of memory is not pushed into it again."""
    try:
        from .tasks.activity import ACTIVITY
        return ACTIVITY.busy()
    except Exception:
        if not _WARNED:   # read by every warm-up poll: once is enough
            _WARNED.append(True)
            _LOG.warning('Reading whether a task is running failed; warm-ups do not wait for it', exc_info=True)
        return False
