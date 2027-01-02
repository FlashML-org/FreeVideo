"""What of the card this process may have, and that it takes no more. See the package for how it is used."""
import contextlib
import os
import threading

GB = 1e9
_lock = threading.RLock()
WRONG = 5
_readers, _limits, _open, _told, _wrong, _seen = {}, {}, set(), set(), {}, {}     # by the number of the card. _limits: (the share before, cap, keep); _told: Windows' word bounds it
locked = [0]            # bytes of memory of our own, outside of torch, that the card reads by itself: whoever locks some adds it here
_cards = {}             # by the number of the card: its WholeCard, or how often it could not be read


def _whole(card):
    """What of the whole card is free, all programs counted; None: not known. One that could not be read WRONG times in a row is not asked again."""
    with _lock:
        known = _cards.get(card, 0)
        if isinstance(known, int) and known >= WRONG:
            return None
        try:
            if isinstance(known, int):
                from .windows import WholeCard
                reader = WholeCard(str(_torch().cuda.get_device_properties(card).uuid))
            else:
                reader = known
            try:
                free = reader.free()
            except OSError:
                reader.close()
                raise
            _cards[card] = reader
            return free
        except (OSError, RuntimeError, AttributeError, ValueError):
            _cards[card] = (known if isinstance(known, int) else 0) + 1
            return None


whole_card = [_whole]   # a callable of the card's number, for left(): CUDA's own word on Windows leaves the other programs out


def _torch():
    import torch
    return torch


def _card(device=None):
    torch = _torch()
    if device is None:
        return torch.cuda.current_device() if torch.cuda.is_available() else None
    if isinstance(device, int):
        return device
    device = torch.device(device)
    if device.type != 'cuda' or not torch.cuda.is_available():     # named, and there is none: the work itself says so, or does without
        return None
    return torch.cuda.current_device() if device.index is None else device.index


def card_full(error):
    """Whether this error says that the card has no memory left. Three say it, each in its own way: the allocator, the driver where it was asked by itself
    (for a stream, an event, the start of a program), and Triton where it loads or starts one of its programs."""
    torch = _torch()
    driver = getattr(torch, 'AcceleratorError', None)
    return (isinstance(error, torch.cuda.OutOfMemoryError) or driver is not None and isinstance(error, driver) and 'out of memory' in str(error).lower()
            or isinstance(error, RuntimeError) and str(error).startswith(('Triton Error [CUDA]: out of memory', 'CUDA error: out of memory', 'CUDA out of memory')))


def read(device=None):
    """Windows' own word: {'local': {'budget_bytes', 'usage_bytes'}, 'nonlocal': ...}, of the card and of the memory the card may read by itself. None elsewhere, or
    where it does not say; one that could not say WRONG times in a row is not asked again."""
    card = _card(device) if os.name == 'nt' else None
    if card is None:
        return None
    with _lock:
        if _wrong.get(card, 0) >= WRONG:
            return None
        try:
            if card not in _readers:
                from .windows import AdapterMemory
                torch = _torch()
                with torch.cuda.device(card):
                    torch.cuda.mem_get_info(card)           # the card's context in this thread, by which it is found
                    _readers[card] = AdapterMemory()
            said = _readers[card].sample()
            usable = said['local']['budget_bytes'] > 0 and said['local']['usage_bytes'] >= 0
            _wrong[card] = 0
            return said if usable else None
        except (OSError, RuntimeError, AttributeError, KeyError, TypeError, ValueError):
            _wrong[card] = _wrong.get(card, 0) + 1
            with contextlib.suppress(OSError, RuntimeError, AttributeError, KeyError):
                _readers.pop(card).close()                  # found anew the next time
            return None


def says(device=None, *, torch=None):
    """What the driver says: bytes of the card that are free, and all it has, as bare figures of one moment, for a report or for work that keeps an account
    of its own. left() is what may be counted on."""
    return (torch or _torch()).cuda.mem_get_info(*(() if device is None else (device,)))


def free(device=None, *, torch=None):
    """The first of them."""
    return int(says(device, torch=torch)[0])


def size(device=None, *, torch=None):
    """Bytes the card has in all."""
    return int(says(device, torch=torch)[1])


def allow(size, total=None, *, torch=None):
    """The allocator may hold so many bytes of `total` from here on, None: as many as it likes. For the same work; hold() follows what there is."""
    (torch or _torch()).cuda.set_per_process_memory_fraction(1. if size is None else size / total)


def reserved(device=None):
    """Bytes the allocator of this process holds now, its cache included."""
    card = _card(device)
    return 0 if card is None else int(_torch().cuda.memory_reserved(card))


def empty(device=None):
    """The blocks the allocator keeps for later go back to the card."""
    if _card(device) is not None:
        _torch().cuda.empty_cache()


def left(device=None, said=None):
    """Bytes of the card beyond what the allocator holds now: the least of what the driver, Windows' budget and the whole card say. For what stays on the card.
    None: no card of this kind."""
    card = _card(device)
    if card is None:
        return None
    found, said = [int(_torch().cuda.mem_get_info(card)[0])], said or read(card)
    if said:
        found.append(said['local']['budget_bytes'] - max(said['local']['usage_bytes'], reserved(card)))     # what was moved out is the allocator's still, and no room
        if whole_card[0] is not None and (free := whole_card[0](card)) is not None:
            found.append(int(free))
    return max(0, min(found))


def share(device=None, *, cap=None, keep=None, said=None):
    """The most the allocator may hold by now, its own counted once, less `keep`: what hold() sets. Read only. None: nothing bounds it. What other programs have
    of the card is not taken off a second time (whole_card): Windows' budget allows for them, and a picture that can be made must not become too large."""
    card = _card(device)
    if card is None:
        return None
    _, known_cap, known_keep = _limits.get(card) or (None, None, 0)
    cap, keep = known_cap if cap is None else cap, known_keep if keep is None else keep
    said, bounds = None if card in _open else said or read(card), []
    if cap is not None:
        bounds.append(cap)
    if said:
        ours, local = reserved(card), said['local']
        bounds += [ours + int(_torch().cuda.mem_get_info(card)[0]) - keep, local['budget_bytes'] - max(0, local['usage_bytes'] - ours) - keep]
    return max(0, int(min(bounds))) if bounds else None


def most(device=None):
    """Bytes this process could have if nobody else wanted any of the card, `cap` counted. Whatever can be seen in the picture goes by this."""
    card = _card(device)
    if card is None:
        return None
    torch = _torch()
    total = torch.cuda.mem_get_info(card)[1]
    before, cap, _ = _limits.get(card) or (torch.cuda.get_per_process_memory_fraction(card), None, 0)
    return int(min(total * before, total if cap is None else cap))


def hold(device=None, *, cap=None, keep=None, said=None, least=0):
    """From now on the allocator takes no more than share() says: there is now less `keep`, and never more than `cap` (what the person allows, or a test). -> the
    limit in bytes, None where there is none: not Windows and no cap, or after let_go(). Said again without them, cap and keep are those of before; where
    Windows does not say any more, the limit stays as it was. `least`: not below this, `cap` apart: a limit under what is held already
    gives nothing back, it only ends the work at its next allocation."""
    card = _card(device)
    if card is None:
        return None
    with _lock:
        torch = _torch()
        now, known = torch.cuda.get_per_process_memory_fraction(card), _limits.get(card)
        before, known_cap, known_keep = known or (now, None, 0)
        cap, keep = known_cap if cap is None else cap, known_keep if keep is None else keep
        said = said or read(card)
        limit, total = share(card, cap=cap, keep=keep, said=said), torch.cuda.mem_get_info(card)[1]
        if limit is None and known is None:
            return None
        if card in _told and said is None and card not in _open:
            limit = min(int(now * total), total if limit is None else limit)
        if limit is not None and least:
            limit = max(limit, least if cap is None else min(least, cap))
        if said is not None:
            _told.add(card)
        _limits[card] = before, cap, keep
        torch.cuda.set_per_process_memory_fraction(before if limit is None else max(0., min(before, limit / total)), card)
        return None if limit is None else int(min(limit, before * total))


def spare(device=None):
    """What hold() leaves free of the budget (`keep`); 0 without a limit."""
    return ((_limits.get(_card(device)) or (None, None, 0))[2] or 0) if _limits else 0


def held(device=None):
    return _card(device) in _limits


def off(device=None):
    """No limit of ours any more, and the next hold() counts."""
    card = _card(device)
    with _lock:
        _open.discard(card), _told.discard(card)
        if card in _limits:
            _torch().cuda.set_per_process_memory_fraction(_limits.pop(card)[0], card)


def let_go(device=None):
    """Nothing smaller is left to try. What there is no longer bounds it, `cap` still does, until off(): it goes on and pace watches that it is not slow. Nobody
    is refused by an estimate. False: nothing but `cap` bounded it, so this changes nothing."""
    card = _card(device)
    with _lock:
        if card not in _told or card not in _limits or card in _open:
            return False
        _open.add(card)
        hold(card)
        return True


@contextlib.contextmanager
def limited(device=None, *, cap=None, keep=None):
    """Held to what there is for a piece of work, and as before it afterwards. One inside another: the smaller cap counts, and the outer one comes back."""
    card = _card(device)
    with _lock:
        outer = _limits.get(card), card in _open, card in _told
        now = None if card is None else _torch().cuda.get_per_process_memory_fraction(card)
        _open.discard(card)
        if outer[0] and outer[0][1] is not None:
            cap = outer[0][1] if cap is None else min(cap, outer[0][1])
        hold(device, cap=cap, keep=keep)
    try:
        yield
    finally:
        with _lock:
            off(device)
            if outer[0]:
                _limits[card] = outer[0]
                for had, all_ in zip(outer[1:], (_open, _told)):
                    all_.add(card) if had else None
                _torch().cuda.set_per_process_memory_fraction(now, card)
                hold(device)


def ask(size, device=None, *, give=None):
    """Whether `size` bytes more fit now. First the allocator's own cache counts, then give(bytes) lets go of what can be had again and says how much that was.
    False: the smaller way. Never a reason to refuse: where there is none, it is simply tried."""
    card = _card(device)
    if card is None:
        return True
    torch = _torch()

    def short():
        room = left(card) + reserved(card) - int(torch.cuda.memory_allocated(card))
        known = _limits.get(card)
        if known and known[1] is not None:
            room = min(room, known[1] - int(torch.cuda.memory_allocated(card)))
        return size - room
    missing = short()
    if missing > 0 and give is not None and give(missing):
        missing = short()
    if held(card):
        hold(card)
    return missing <= 0


def look(device=None, said=None):
    """Notes what Windows says now (or `said`, read just before), for facts(). -> bytes in use beyond its budget; None where it does not say."""
    said = said or read(device)
    if said is None:
        return None
    shared = (said.get('nonlocal') or {}).get('usage_bytes', 0)
    try:
        ours = locked[0] + _torch().cuda.memory.host_memory_stats().get('allocated_bytes.current', 0)
    except (AttributeError, RuntimeError):
        ours = locked[0]
    now = dict(budget_bytes=said['local']['budget_bytes'], used_bytes=said['local']['usage_bytes'], shared_bytes=shared, moved_bytes=max(0, shared - ours))
    now['over_bytes'] = max(0, now['used_bytes'] - now['budget_bytes'])
    card = _card(device)
    with _lock:
        before = _seen.setdefault(card, now)
        _seen[card] = {name: (min if name == 'budget_bytes' else max)(before[name], n) for name, n in now.items()}
    return now['used_bytes'] - now['budget_bytes']


def facts(device=None):
    """For the report, since the last call: the least that Windows gave (budget_bytes), the most that was used of the card and how far beyond the budget
    (used_bytes, over_bytes), the most of the main memory that the card used (shared_bytes) and what of that we did not lock there ourselves (moved_bytes). {} where nobody says."""
    look(device)
    with _lock:
        return _seen.pop(_card(device), {})
