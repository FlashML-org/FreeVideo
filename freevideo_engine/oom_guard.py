"""One more try after a memory failure: the card is given over to this work and the work runs again once, with its floor.

    oom_guard(kind, run, floor)     run(setting) is called with None first; when it fails for want of memory and
                                    the failure is recognised, everything on the card that is not this work's is
                                    let go, the free memory is read again, and run(floor) is called once
    ..., waits=Waits(...)           where that does not fit either, the shared waiting (card_wait) says when there is room on
                                    the card, and run(floor) is called again by itself: nothing to press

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
SAID_EVERY = 15.   # seconds between two words that it still waits: after a silence the page takes it for stuck
_LOCK = threading.Lock()
_RECOVERED = []
STREAM = False   # set by the engine child, where stdout is the event stream; elsewhere the log carries it
_WARNED = []


class Waits:
    """How one piece of work waits for room on the card. It holds nothing meanwhile: run() takes its lock and gives it back.

    ``name``: card_room.NAMES'. ``stopped``: whether the person, or a video that takes the card, ended it. ``said``: called
    with True while it waits for what others hold, with False once it goes on."""
    def __init__(self, name, *, device=None, stopped=lambda: False, said=lambda waits: None):
        from .card_wait import Wait
        self.wait, self.stopped, self.said = Wait(device, name), stopped, said
        self.alone = 0

    def again(self):
        """True: it is worth another run. InterruptedError where it was ended."""
        from .card_wait import AGAIN, CANCELLED
        told = []

        def said(seconds):
            if not told or seconds - told[-1] >= SAID_EVERY:
                self.said(True)
                told.append(seconds)
        ended = self.wait.again(stopped=self.stopped, said=said)
        if ended == CANCELLED:
            raise InterruptedError('cancelled')
        if told:
            self.said(False)
        elif ended == AGAIN:
            self.alone += 1     # nobody else holds the card: the same again once, in case one had just left, and not for ever
        return ended == AGAIN and self.alone <= 1


def of_the_card(error):
    """Whether it was the card's memory that ran out: the computer's own does not come back with room on the card."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, MemoryError) or getattr(error, 'oom_killed', False) or 'ram_pressure' in (getattr(error, 'code', None), str(error), getattr(error, 'reason', None)):
            return False
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return True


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
            from . import room
            card = room.free(torch=torch)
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


def oom_guard(kind, run, floor, *, server=None, steward=None, recognise=is_oom, label=None, waits=None):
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
        from .steward import STEWARD as steward
    started = time.perf_counter()
    try:
        steward.give_card(kind, server=server)
    except BlockingIOError:
        if waits is None or not of_the_card(first):
            raise first   # a video holds the card now; the caller waits as it always did
    except Exception:
        _LOG.exception('Freeing the card before the memory retry failed')
    card, host = free_memory()
    _LOG.warning('%s ran out of memory (%s); running again with its floor', label or kind, type(first).__name__)
    while True:
        try:
            result = run(floor)
            break
        except BaseException as second:
            if isinstance(second, (KeyboardInterrupt, SystemExit)):
                raise
            if waits is None or not recognise(second) or not of_the_card(second) or not waits.again():
                raise second from first
        try:
            steward.give_card(kind, server=server)
        except BlockingIOError:
            pass        # a video took it: run() says so, or finds no room and waits behind it
        except Exception:
            _LOG.exception('Freeing the card after the wait failed')
    _note(kind=kind, label=label or kind, first_error=type(first).__name__, free_card_bytes=card,
          free_host_bytes=host, **({'card_wait': waits.wait.record()} if waits is not None and waits.wait.record() else {}), seconds=round(time.perf_counter() - started, 1))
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
