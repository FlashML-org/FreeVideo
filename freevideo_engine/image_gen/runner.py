"""What the image worker asks of a picture model besides pictures: to make room while it waits for the next one.

The worker keeps a model after its picture. The video model, another picture model or another program may need that memory
before the next picture does, so every model says here how it gives it back. One that leaves a part out cannot be made at
all: otherwise the worker would find nothing to call, and the model would stay on the card with nobody told.

How a model does it is its own affair, and so is how it draws."""
from abc import ABC, abstractmethod


class PictureRunner(ABC):
    # The whole model is on the card with the decoder, so the next picture loads nothing: the wait may be long.
    full_card = False
    # Leaving the card means writing the model to host memory first, which takes longer than the next work can wait.
    copies_to_leave = False
    # The long wait is given only where a reserve stays free on the card.
    long_wait_needs_room = False

    @property
    def host_least_bytes(self):
        """Host memory the wait leaves free for others."""
        from .keep import HOST_LEAST_BYTES
        return HOST_LEAST_BYTES

    @abstractmethod
    def generate(self, prompt, *, width, height, **request):
        """One picture. It ends with InterruptedError soon after ``cancel()`` is true."""

    @abstractmethod
    def give_back(self, card=0, host=0):
        """Let go of about ``card`` bytes of the card and ``host`` bytes of host memory, and stay usable.

        True: it gave what it could and goes on waiting. False: there is nothing left to give, or it can only go whole, and
        the worker closes it. On a Mac both are the same memory, so moving a part from one to the other gives nothing."""

    @abstractmethod
    def slim(self):
        """Let go of what can be loaded again and keep the rest, before a video. False when no such part exists."""

    @abstractmethod
    def at_boundary(self):
        """False when a failure left it part-way through its layers: it is then loaded again."""

    @abstractmethod
    def stats(self):
        """Where the last picture was placed and what it took, for the report."""

    @abstractmethod
    def close(self):
        """Let go of everything. Twice is as good as once."""

    # ``idle(should_stop)`` and ``prepare(setup, should_stop)``, which load ahead of the next picture, are there only on the
    # models that do.
