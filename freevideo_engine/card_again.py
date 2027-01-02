"""One piece of work on the card made once more where the card was full, for the small programs beside the video models (sound, frames between, voices).
What the card has, and the limit on it, is freevideo_engine.room's."""
import contextlib

KEEP = 2 ** 28      # bytes of the card left alone by those programs: what CUDA takes outside of torch while they work


@contextlib.contextmanager
def unbounded(device=None):
    """This one piece without our limit (room.let_go: slower on Windows, but it is made). The limit is there again after it."""
    from . import room
    with room.limited(device):
        room.let_go(device)
        yield


def again(run, device=None, *, smaller=None):
    """run(). Where the card was full, the same again: first with torch's cache given back, then this once without our limit. Last smaller(), which may change
    the result and says whether there was such a way, and then the same from the start. The error of the last try is raised.

    Every try begins with the same random numbers, so what is made does not tell how many there were."""
    import torch
    from . import room

    def loose():
        with unbounded(device):
            return run()
    began = _random(device)
    tries = [run, run, *([loose] if room.held(device) else [])]
    while True:
        try:
            return tries.pop(0)()
        except Exception as error:
            if not room.card_full(error):
                raise
            if not tries:
                if smaller is None or not smaller():
                    raise
                tries = [run, *([loose] if room.held(device) else [])]
        # Out of the handler: until it ends, the error holds what the failed try had on the card.
        torch.cuda.empty_cache()
        if room.held(device):
            room.hold(device)
        _restore(began)


def full(error):
    """Whether the card had no room for this, or the work was stopped because it waited for its own memory (room.pace): both end as "not enough memory",
    which the service answers by giving the card over to it and starting once more in the way that needs the least."""
    from . import room
    return isinstance(error, room.pace.Stopped) or room.card_full(error)


def _card(device):
    import torch
    return torch.cuda.is_available() and torch.device('cuda' if device is None else device).type == 'cuda'


def _random(device):
    import random
    import numpy as np
    import torch
    return device, random.getstate(), np.random.get_state(), torch.get_rng_state(), torch.cuda.get_rng_state() if _card(device) else None


def _restore(began):
    import random
    import numpy as np
    import torch
    _, own, numpy, processor, card = began
    random.setstate(own)
    np.random.set_state(numpy)
    torch.set_rng_state(processor)
    if card is not None:
        torch.cuda.set_rng_state(card)
