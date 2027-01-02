"""Which pieces of a model stay, and which leave first: one rule for every model. Names and numbers in, names out; nothing is moved or read here.

A model is wanted in the same order again and again. What stays follows a list the model gives, those first that gain most from staying. What has to
leave in the middle of a pass is what is wanted again last. This file needs nothing but Python."""


def staying(pieces, room, most=None, gaps=True):
    """The names of those that stay: `pieces` are (name, bytes) in the order of the list, `room` the bytes there are, `most` how many at most.
    gaps: one that does not fit is passed over, and a smaller one behind it may still stay; else the list ends there."""
    found, taken = [], 0
    for name, size in pieces:
        if most is not None and len(found) >= most:
            break
        if size <= 0:
            continue
        if taken + size <= room:
            found.append(name)
            taken += size
        elif not gaps:
            break
    return found


def leaving(there, now, count):
    """Those of `there` (numbers in the order the `count` pieces are wanted in) in the order they leave while piece `now` is at work: first the one
    whose next turn is farthest."""
    return sorted(there, key=lambda each: (each - now) % count, reverse=True)
