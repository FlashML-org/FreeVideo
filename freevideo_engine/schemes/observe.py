"""Writes down, beside a video being made, what resolve.py would have chosen and whether the program chose that.

It changes nothing about the video. Every text it writes comes from the scheme files or the lists here: anything else
is 'other'. Standard library, read.py and resolve.py only.
"""
import builtins
import functools
import os
import re
import sys

from . import read, resolve

SCHEMA = 1
SWITCH = 'FREEVIDEO_SCHEMES_RECORD'
PAGE = 'FREEVIDEO_ACCEL_PAGE'         # accel_use.SWITCH
MODEL = 'vdn'
TIERS = ('light', 'medium', 'high', 'max', 'fast')
CLASSES = ('speed', 'style', 'other')
# The engine's names for a pair of backends (attention.ALIASES; test_schemes_observe keeps the two alike).
ATTENTION = {'original': 'cudnn/fa4', 'dense': 'cudnn/cudnn', 'sage2': 'sage2/sage2', 'sage2-window': 'cudnn/sage2',
             'fa2-window': 'cudnn/fa2', 'sdpa': 'torch-flash/torch-flash'}
REASONS = ('profile', 'history', 'compatibility')   # when several apply, the first here is named
WHYS = ('kernel', 'memory', 'request', 'retry', 'unexplained') + REASONS
STATES = ('recommended', 'original', 'untested', 'cannot_run')
KEYS = ('precision', 'attention_global', 'attention_window', 'steps', 'two_pass', 'refine_steps', 'step_cache')


def _piece(data, slot, name):
    """The id of the scheme piece a program's name stands for, in the slot's own family."""
    family = 'attention' if slot.startswith('attention_') else slot
    identity = '%s/%s' % (family, name)
    return identity if identity in data['pieces'] else 'other'


def _count(value):
    return value if type(value) is int else None


def _chosen(data, engine, sampling, precision, step_cache):
    named = str(engine.get('attention') or '')
    legs = ATTENTION.get(named, named).split('/')
    two_pass = bool(sampling.get('enabled'))
    step_cache = step_cache or engine.get('step_cache')
    return {'precision': _piece(data, 'precision', precision),
            'attention_global': _piece(data, 'attention_global', legs[0]),
            'attention_window': _piece(data, 'attention_window', legs[-1]),
            'steps': _count(sampling.get('base_steps')),
            'two_pass': two_pass,
            # A single pass has no second one, whatever number is carried beside it.
            'refine_steps': _count(sampling.get('refine_steps')) if two_pass else 0,
            'step_cache': None if step_cache in (None, 'none') else _piece(data, 'step_cache', step_cache)}


def _expected(used, sampler):
    def first(slot):
        return used.get(slot + '/1', {}).get('id')
    two_pass = bool(sampler.get('two_pass'))
    return {'precision': first('precision'), 'attention_global': first('attention_global'),
            'attention_window': first('attention_window'), 'steps': sampler.get('steps'), 'two_pass': two_pass,
            'refine_steps': sampler.get('refine_steps') if two_pass else 0, 'step_cache': first('step_cache')}


def _first_choice(data, tier, slot):
    for row in data['rows']:
        if row['when'].get('model') == MODEL and row['when'].get('tier') == tier:
            return data['pieces'].get((row['stack'].get(slot) or [None])[0], {})
    return {}


def _lora(row):
    """A class and a strength, never the file. A LoRA a person put on says nothing here about what it is for."""
    row = row if isinstance(row, dict) else {}
    # only_factors: the fastest mode's own adapter (fast_tier.adapter_row).
    kind = 'speed' if row.get('only_factors') is True else row.get('class')
    strength = row.get('strength')
    if type(strength) not in (int, float) or not -100 <= strength <= 100:   # not a number is outside too
        strength = 0
    return {'class': kind if kind in CLASSES else 'other', 'strength': strength}


def observe(*, engine, sampling, precision, tier, fast, step_cache, loras, machine, attempt, reasons, asked=True):
    """asked: whether the request asked for a step cache; engine: the engine options the program runs with; sampling: its sampling plan; precision: of the installed
    weights; step_cache: the one it runs with; machine: as resolve takes it; reasons: those of REASONS that apply."""
    data = read.load()
    tier = 'fast' if fast else tier if tier in TIERS else 'other'
    chosen = _chosen(data, engine, sampling, precision, step_cache)
    expected, state, stack_id = dict.fromkeys(KEYS), None, None
    stack = [] if tier == 'other' else resolve.start(data, MODEL, tier, machine)
    if stack:
        got = resolve.resolve(data, stack, machine)
        expected, state, stack_id = _expected(got['used'], got['sampler']), got['state'], got['stack_id']
    elif tier != 'other':
        state = 'cannot_run'
    differs = []
    for key in KEYS if stack else ():
        if chosen[key] == expected[key]:
            continue
        kernel = _first_choice(data, tier, key).get('needs_kernel') if key.startswith('attention_') else None
        if kernel is not None and kernel not in machine.get('kernels', ()):
            why = 'kernel'
        elif key == 'step_cache' and chosen[key] is None:
            why = 'memory' if asked else 'request'      # the planner took off what was asked for, or nobody asked
        elif attempt > 1:
            why = 'retry'
        else:
            why = next((name for name in REASONS if name in reasons), 'unexplained')
        differs.append({'what': key, 'why': why})
    return {'schema': SCHEMA, 'attempt': int(attempt), 'scheme': MODEL, 'tier': tier, 'chosen': chosen,
            'expected': expected, 'state': state, 'stack_id': stack_id, 'loras': [_lora(row) for row in loras],
            'differs': differs}


def record(report, **facts):
    """Appends observe(**facts) to report['schemes'] where that is on. Never raises: a failure leaves only the error's type."""
    try:
        # The comparison is for the acceleration page: without one it is not made, unless its own switch asks for it.
        if os.environ.get(SWITCH, os.environ.get(PAGE)) != '1':
            return
        if sys.platform == 'darwin':
            report.setdefault('schemes', []).append({'schema': SCHEMA, 'not_connected': True})
            return
        report.setdefault('schemes', []).append(observe(**facts))
    except Exception as error:   # noqa: BLE001 - a note beside the video must never stop it
        try:
            attempt = facts.get('attempt')
            report.setdefault('schemes', []).append(
                {'schema': SCHEMA, 'attempt': attempt if type(attempt) is int else 0, 'error': type(error).__name__})
        except Exception:   # noqa: BLE001
            pass


@functools.lru_cache(maxsize=1)
def _shipped():
    """The ids of the pieces that come with FreeVideo; one a person or a plugin adds is not among them."""
    return frozenset(read.load()['pieces'])


def _value(key, value):
    if value is None or key == 'two_pass' and type(value) is bool:
        return value
    if key in ('steps', 'refine_steps'):
        return value if type(value) is int and 0 <= value <= 1000 else 'other'
    return value if key != 'two_pass' and isinstance(value, str) and value in _shipped() else 'other'


def _known(value, names):
    return value if isinstance(value, str) and value in names else 'other'


def _is_error(name):
    kind = getattr(builtins, name, None) if isinstance(name, str) else None
    return name in ('Invalid', 'JSONDecodeError') or isinstance(kind, type) and issubclass(kind, BaseException)


def _public_row(row):
    attempt = row.get('attempt')
    head = {'schema': SCHEMA, 'attempt': attempt if type(attempt) is int and 0 <= attempt <= 100 else 0}
    if row.get('not_connected') is True:
        return {'schema': SCHEMA, 'not_connected': True}
    if 'error' in row:
        return dict(head, error=row['error'] if _is_error(row['error']) else 'other')
    chosen, expected = ({key: _value(key, side.get(key)) for key in KEYS} for side in
                        (row[name] if isinstance(row.get(name), dict) else {} for name in ('chosen', 'expected')))
    loras, differs = (row[name] if isinstance(row.get(name), list) else [] for name in ('loras', 'differs'))
    stack_id = row.get('stack_id')
    return dict(head, scheme=_known(row.get('scheme'), (MODEL,)), tier=_known(row.get('tier'), TIERS),
                chosen=chosen, expected=expected,
                state=None if row.get('state') is None else _known(row['state'], STATES),
                stack_id=stack_id if isinstance(stack_id, str) and re.fullmatch('[0-9a-f]{12}', stack_id) else None,
                loras=[_lora(lora) for lora in loras[:16]],
                differs=[{'what': _known(found.get('what'), KEYS), 'why': _known(found.get('why'), WHYS)}
                         for found in differs[:len(KEYS)] if isinstance(found, dict)])


def public(rows):
    """report['schemes'] as a diagnostic report carries it: these fields and no others, each checked again here, so that
    a field added to the record later does not leave with it. At most the first and the last seven attempts."""
    rows = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    return [_public_row(row) for row in (rows if len(rows) <= 8 else rows[:1] + rows[-7:])]
