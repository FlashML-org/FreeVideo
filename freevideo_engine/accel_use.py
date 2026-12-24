"""The set chosen on the launcher's acceleration page, as the service that makes videos needs it.

A set is chosen for all videos to come and may be one nobody has tried on this computer. So a video it fails for is made
again without it (fast_fallback), and a set that fails for two videos one after the other is given up: videos are made as
recommended again until something else is chosen. Each request says which choice it was queued with (accel_sets `at`), so a
failure counts against that one alone, and what still waits with one given up is made without it from the start.
"""
import logging
import os
from pathlib import Path
import threading

SWITCH = 'FREEVIDEO_ACCEL_PAGE'
LEVEL = 'acceleration'          # what such a request names itself (generation.REQUESTED_LEVELS)
IN_A_ROW = 2
GIVEN_UP = 8                    # choices given up that are remembered, for what still waits with them
_lock, _machine = threading.Lock(), {}


def shown():
    """Whether there is an acceleration page at all: the launcher asks this for the page, and everything here asks it for what was
    chosen there. Without the page nothing says so anywhere, and a set chosen while there was one stays in its file and
    counts for nothing: every video is made as recommended."""
    return os.environ.get(SWITCH) == '1'


def _sets(root):
    from .accel_sets import Sets
    return Sets(root)


def machine(root):
    """accel_facts.machine_facts, asked again only when the installation's record was written since: the card stays the same
    while this process runs, and weights of another precision are recorded there."""
    from .accel_facts import machine_facts
    from .long_paths import io_path
    try:
        said = io_path(Path(root) / 'machine.json').stat()
        stamp = said.st_mtime_ns, said.st_size
    except OSError:
        stamp = None
    with _lock:
        kept = _machine.get(str(root))
        if kept is None or kept[0] != stamp:
            kept = _machine[str(root)] = stamp, machine_facts()
        return kept[1]


def _in_use(root):
    if not shown():
        return None
    try:
        return _sets(root).read()['using']
    except OSError:
        return None                 # it cannot be read now: a video is made as recommended


def request(root, data=None, facts=None, using=None):
    """What a video's request says for the chosen set (accel_page.as_request); None: the recommended one, nothing to say."""
    using = using or _in_use(root)
    if not using:
        return None
    from .accel_page import as_request
    from .schemes import read
    return as_request(data or read.load(), using['stack'], facts or machine(root))


def chosen(root, data=None, facts=None):
    """The chosen set as Create shows it: {at, name, original, request}; None: the recommended one. `at` changes with every
    choice, `name` is the person's own ('' when it was never saved)."""
    if not shown():
        return None
    from .accel_bench import Bench
    from .schemes import read
    try:
        kept = _sets(root).read()
    except OSError:
        return None
    using = kept['using']
    if not using:
        return None
    data, facts = data or read.load(), facts or machine(root)
    said = request(root, data, facts, using)
    if said is None:
        return None                 # a piece of it is not usable any more: videos are made as recommended
    bench = Bench(data, facts)
    original = bench.ready_made('original')
    return dict(at=str(using.get('at') or ''), request=said, original=bool(original) and bench.alike(original, using['stack']),
                name=next((row['name'] for row in kept['sets'] if bench.alike(row['stack'], using['stack'])), ''))


def first_word(root):
    """The chosen set for the page's first document: what chosen() says and whether its steps are a level's; None: the
    recommended one."""
    if not _in_use(root):
        return None                     # nearly always: nothing else is read
    said = chosen(root)
    return said and dict(said, level=card_start(lambda: root).get('quality') is not None)


def own_steps(inputs, said):
    """Whether a request's steps are the set's and no level's."""
    def row(values):
        two, cache = values.get('two_pass') is not False, values.get('step_cache')
        fast = values.get('fast_mode')
        return (None if fast in (None, '', 'none') else fast, int(values.get('base_steps') or 8), two,
                int(values.get('refine_steps') or 3) if two else 3, None if cache in (None, '', 'none') else cache,
                float(values.get('upscale_factor') or 2) if two else 2.)
    if inputs.get('continue_from'):
        return False
    try:
        mine = row(inputs)
        return mine == row(said) and _level(*mine) is None
    except (TypeError, ValueError):
        return False


def stamp(prompt, node, root):
    """Write the chosen attention, and which choice it was, into a request as it is queued. It goes with every level, and a set
    chosen later changes nothing already waiting. A page that has not yet seen the set in use sends the steps of an earlier
    one with its `at`: those are made as they are, without the attention of a set they do not belong to. A second pass and an upscale go on from a finished video and take what that one had."""
    from .generation import ATTENTION_KEY, REQUESTED_LEVEL_KEY, SET_KEY, requested_level
    inputs = (prompt.get(node) or {}).get('inputs')
    if not isinstance(inputs, dict):
        return
    inputs.pop(ATTENTION_KEY, None)         # only what is chosen here, never what a file or another program says
    seen = inputs.pop(SET_KEY, None)
    if not shown() and requested_level(prompt, node) == LEVEL:
        inputs.pop(REQUESTED_LEVEL_KEY)     # its steps are left, like any others
    if inputs.get('refine_from') or inputs.get('upscale_from'):
        return
    try:
        folder = root()
        using = _in_use(folder)
        if using and seen and requested_level(prompt, node) == LEVEL and seen != using.get('at'):
            return
        said = using and request(folder, using=using)
    except Exception:                       # noqa: BLE001 - the video is made as recommended
        logging.exception('[FreeVideo] The chosen acceleration could not be read')
        return
    if said:
        inputs[SET_KEY] = str(using.get('at') or '')
        if not requested_level(prompt, node) and own_steps(inputs, said):
            inputs[REQUESTED_LEVEL_KEY] = LEVEL     # a canvas card or a program with the set's steps: the set, as in Create
        if said['attention']:
            inputs[ATTENTION_KEY] = said['attention']


def queued(level, attention, at):
    """What a request says of a set (the level it names, the attention, which choice), as it counts now. Queued while there was
    a page, or by a browser that still has one open, it says nothing without the page: its steps are left, like any others."""
    return (level, attention, at) if shown() else (None if level == LEVEL else level, '', '')


def _level(fast, steps, two_pass, refine, cache, upscale):
    """The level with exactly these steps. 20 steps without a step cache were Max once; here they are not, as Max has one."""
    from . import tiers
    from .comfy_bridge import request_level
    name = request_level(fast, steps, two_pass, refine, cache, upscale)
    return None if name in tiers.TIERS and tiers.TIERS[name]['step_cache'] != cache else name


def card_start(root):
    """The set in use as a canvas card keeps a quality (canvas_objects.SAMPLING_SETTINGS), for a card nobody has chosen one
    on: the name of a level where its steps are one, else its steps. None: the recommended set, the card's own default."""
    try:
        said = request(root())
    except Exception:                       # noqa: BLE001 - the card is made as recommended
        logging.exception('[FreeVideo] The chosen acceleration could not be read')
        return None
    if not said:
        return None
    two, cache = said['two_pass'], said.get('step_cache') or 'none'
    fast = None if said.get('fast_mode') in (None, '', 'none') else said['fast_mode']
    level = _level(fast, said['base_steps'], two, said['refine_steps'], None if cache == 'none' else cache,
                   float(said['upscale_factor']) if two else 2)
    if level:
        return {'quality': level, 'pass': 'on' if two else 'off'}
    return {'pass': 'on' if two else 'off', 'base_steps': said['base_steps'], 'step_cache': cache,
            **({'refine_steps': said['refine_steps'], 'upscale_factor': str(said['upscale_factor'])} if two else {})}


def _gone(value):
    return [at for at in value.get('given_up') or [] if isinstance(at, str)] if isinstance(value.get('given_up'), list) else []


def _failing(value, at):
    row = value.get('failing')
    count = row.get('count') if isinstance(row, dict) and row.get('at') == at else 0
    return count if type(count) is int else 0


def given_up(root, at):
    """Whether this choice failed for two videos in a row, so that one still waiting with it is made without it."""
    try:
        return bool(at) and at in _gone(_sets(root).read())
    except OSError:
        return False


def ended(root, at, failed):
    """A video queued with the choice `at` ended. `failed`: the set did not finish it, and the video was made without it.
    Returns whether the set in use was given up for it: another one chosen since stays."""
    def change(value):
        count = _failing(value, at) + 1 if failed else 0
        value.pop('failing', None)
        if 0 < count < IN_A_ROW:
            value['failing'] = dict(at=at, count=count)
        if count < IN_A_ROW:
            return False
        value['given_up'] = ([one for one in _gone(value) if one != at] + [at])[-GIVEN_UP:]
        if (value.get('using') or {}).get('at') != at:
            return False
        value['using'] = None
        return True
    if not at or not shown():
        return False
    sets = _sets(root)
    try:
        if not failed and not _failing(sets.read(), at):
            return False            # nothing to write after every video
        gone = sets.change(change)
    except OSError as error:
        logging.warning('[FreeVideo] How the chosen acceleration did could not be kept: %s', type(error).__name__)
        return False
    if gone:
        logging.warning('[FreeVideo] The chosen acceleration failed for %d videos; videos are made as recommended again.', IN_A_ROW)
    return gone


def told(root):
    """chosen(root()) for a page; None when it cannot be read: the page goes on with its own levels."""
    try:
        return chosen(root())
    except Exception:                       # noqa: BLE001
        logging.exception('[FreeVideo] The chosen acceleration could not be read')
        return None


def last_given_up(root):
    """The choice given up last, '' for none, for a page that still follows it: a level the person chose stays then."""
    if not shown():
        return ''
    try:
        return (_gone(_sets(root()).read()) or [''])[-1]
    except Exception:                       # noqa: BLE001
        return ''


def register_routes(server, web, root):
    @server.routes.get('/freevideo/acceleration')
    async def acceleration(_request):
        import asyncio
        return web.json_response(dict(chosen=await asyncio.to_thread(told, root)), headers={'Cache-Control': 'no-store'})
