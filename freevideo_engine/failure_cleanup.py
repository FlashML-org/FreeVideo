"""Release failed inference frames after their diagnostic evidence is saved."""
import sys

SHARED_INPUTS = ('freevideo_engine.int8_ops', 'freevideo_engine.image_gen.int8_linear')

# What a worker without any model keeps on the card is some tens of MiB.
LEFT_BYTES = 256 << 20


def left_on_card(snapshot):
    """After every model was let go: whether something of the failed request is still on the card.

    The next try would have to do with that much less, on a card that was too small already.
    """
    held = (snapshot or {}).get('allocated_bytes')
    return type(held) is int and held >= LEFT_BYTES


def forget_shared_input():
    """The int8 layers keep the input they read last, with its int8 rows, for the layers that read the same one.

    That name belongs to the class: neither the frames of a failed request nor the models let go of it.
    """
    for name in SHARED_INPUTS:
        module = sys.modules.get(name)
        if module is not None:
            module.Int8Linear._last.clear()


def release_exception_frames(error):
    pending, seen, frames = [error], set(), set()
    cleared = 0
    while pending:
        current = pending.pop()
        if not isinstance(current, BaseException) or id(current) in seen:
            continue
        seen.add(id(current))
        pending.extend((current.__cause__, current.__context__))
        children = getattr(current, 'exceptions', ())
        if isinstance(children, (tuple, list)):
            pending.extend(children)
        tb = current.__traceback__
        current.__traceback__ = current.__cause__ = current.__context__ = None
        while tb is not None:
            frame = tb.tb_frame
            if id(frame) not in frames:
                frames.add(id(frame))
                try:
                    frame.clear()
                except RuntimeError:
                    pass  # The caller can still be executing; never clear it.
                else:
                    # Diagnostics inspect f_locals for tensor shapes. On
                    # CPython 3.9/3.12 that dictionary can itself retain tensors
                    # after frame.clear(), until explicitly emptied.
                    frame.f_locals.clear()
                    cleared += 1
            tb = tb.tb_next
    return cleared
