"""Keeps the calls of a long loop on one block of Python's call stack."""
import functools

SLOTS = 16500           # of 8 bytes: 129 KB, which makes the block 256 KB


def on_one_stack(run):
    """`run`, with everything it calls on one block.

    Python takes its call stack from the system 16 KB at a time and gives a block back as soon as nothing is on it. Where the calls of a
    loop begin just at the end of a block, each of them asks for a block and returns it, and which loop that is changes with any variable
    added further out: the steps of a film then took about 3% longer. A frame that says it needs more makes the block large enough for
    all that is called from it."""
    @functools.wraps(run)
    def whole(*given, **named):
        return run(*given, **named)
    whole.__code__ = whole.__code__.replace(co_stacksize=SLOTS)
    return whole
