"""Which graphics card the status panel reads: the one FreeVideo works on now, or the one its next video goes to.

With several cards the queue says it (tasks/engine_pool.card_now). With one, it is the card a run's process is given:
the first that CUDA_VISIBLE_DEVICES names, else the installation's (testing.environment). What cannot be told is None,
and then the panel shows no card: another card's figures would read as this one's.
"""
import json
import os
import time

from .long_paths import io_path

ASK_AGAIN_SECONDS = 60      # a list of cards that could not be read is asked for again after this
_NAMED = {}                 # (the entry, CUDA_DEVICE_ORDER) -> (the card's uuid or None, when it was asked)


def installed():
    """The card this installation was set up on (machine.json), or None."""
    from .comfy_bridge import installation_root
    try:
        uuid = json.loads((io_path(installation_root()) / 'machine.json').read_text(encoding='utf-8')).get('gpu_uuid')
    except (OSError, ValueError, AttributeError):
        return None
    return uuid if isinstance(uuid, str) and uuid else None


def named(entry, order, clock=time.monotonic):
    """The card one entry of CUDA_VISIBLE_DEVICES names (an index, or the beginning of an identifier), or None. The
    driver numbers the cards by their place in the computer, CUDA by their speed unless told otherwise, so an index
    among different models may name none here (gpu_pool.visible_devices)."""
    key = entry, order
    kept = _NAMED.get(key)
    if kept is None or kept[0] is None and clock() - kept[1] >= ASK_AGAIN_SECONDS:
        from .gpu_pool import enumerate_devices, visible_devices
        found = visible_devices(enumerate_devices(), entry, order)
        kept = _NAMED[key] = found[0].uuid if found else None, clock()
    return kept[0]


def single(environ=None):
    """The card the runs use where they all use one."""
    from .cuda_visible import NAME, hides_every_card
    env = os.environ if environ is None else environ
    value = env.get(NAME)
    if value is None or hides_every_card(value):    # left out of a run's process too (cuda_visible.repair)
        return installed()
    entry = value.split(',')[0].strip()
    # A whole identifier, as every start of the installed program sets it, needs no list of cards.
    return entry if entry.startswith('GPU-') and len(entry) == 40 else named(entry, env.get('CUDA_DEVICE_ORDER'))


def current():
    from .tasks.engine_executor import pool
    cards = pool()
    return single() if cards is None else cards.card_now()
