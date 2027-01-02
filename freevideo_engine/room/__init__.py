"""The card and its memory, for every model there is: one reading, one limit, one way to give back. A model brings its pieces and its computing, never code of
its own for any of this (tests/test_room.py counts the places that still do; they only get fewer).

Windows gives a process more of the card than there is and says nothing: what goes beyond its budget is moved out to the main memory and every step takes
many times as long. So everything that works on the card begins like this, in whatever process it runs:

    from freevideo_engine import room                       # a program of its own process: the folder is named to it, see `load` below

    with room.limited(cap=most_bytes_or_None, keep=reserve):        # no more is taken from here on than there is; what is too much is an error
        if not room.ask(bytes_wanted, give=weights_back):   # before a stage: caches and weights go first
            smaller = True                                  # False: in smaller pieces. Never a reason to refuse
        with room.pace.guard(give=weights_back, smaller=next_smaller_way, keep=write_this_step_down):
            for unit in work:
                ...
                room.beat('decode', unit, 'tile')           # after every small piece: the limit follows what there is, down and up

Words: left() is for deciding what stays on the card, stays.staying() says which pieces that are, stays.leaving() which go first. share() is the limit itself, before it is set. most() is for whatever can be seen in the picture, which must not differ on a busy computer.
Nothing here needs more than torch, and importing it needs not even that. Linux and the Mac: readings as before, a limit only where `cap` asks for one."""
from . import pace, stays  # noqa: F401
from .budget import GB, allow, ask, card_full, facts, free, held, hold, left, let_go, limited, locked, look, most, off, read, reserved, says, share, size, whole_card  # noqa: F401
from .pace import beat  # noqa: F401
