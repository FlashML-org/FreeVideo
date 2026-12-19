"""A CUDA_VISIBLE_DEVICES that hides every graphics card is left out of FreeVideo's own processes.

CUDA reads the list from the left and stops at the first entry it cannot use, so the list hides every card exactly
when its first entry is unusable: empty, a negative number, a word that is not a card, or a number beyond the cards
this computer has. FreeVideo needs a card to run at all, so such a value only stops it; a list that chooses cards
(a valid number or a GPU-/MIG- identifier first) is kept as it is. The variable is removed from the child's
environment only: the system setting stays as the person made it.
"""
import logging
import re
import subprocess

NAME = 'CUDA_VISIBLE_DEVICES'
_COUNT = []


def card_count():
    """How many NVIDIA cards nvidia-smi lists, read once per process; None when it cannot say."""
    if not _COUNT:
        try:
            from .system import nvidia_smi
            from . import subprocess_output
            rows = subprocess_output.output_external([nvidia_smi(), '--query-gpu=index', '--format=csv,noheader'],
                                                     timeout=10)
            _COUNT.append(len([row for row in rows.splitlines() if row.strip()]) or None)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            _COUNT.append(None)
    return _COUNT[0]


def hides_every_card(value, count=None):
    """Whether CUDA would see no card with this value. count is called only for a numeric first entry."""
    if value is None:
        return False
    first = value.split(',')[0].strip()
    if re.fullmatch(r'(?i)(GPU|MIG)-[\w/-]+', first):
        return False
    if not re.fullmatch(r'[+-]?\d+', first):
        return True
    index = int(first)
    if index < 0:
        return True
    found = (count or card_count)()
    return found is not None and index >= found


def repair(env, count=None):
    """Drop a value that hides every card from env (in place); returns the dropped value or None."""
    value = env.get(NAME)
    if not hides_every_card(value, count):
        return None
    env.pop(NAME, None)
    logging.getLogger(__name__).warning('%s=%r hides every graphics card; FreeVideo starts its processes without it',
                                        NAME, value[:60])
    return value
