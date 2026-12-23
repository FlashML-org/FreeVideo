"""Was this generation slower than usual, in which step, and why: the Generation speed page's answers from speed_record's rows.

Only runs of the same kind are compared (speed_record.kind), and only with earlier ones, so an answer does not change
as more videos are made. Fewer than MINIMUM earlier runs give no answer. A cause counts when this run has it and the
usual ones do not, or clearly less; what every run has is `always`. Causes are given with the step they fit, never
with a share of its seconds: two causes in one step cannot be told apart.
"""
from __future__ import annotations

from pathlib import Path
from statistics import median

from .speed_record import IDENTITY, STAGES
from .speed_record import rows as kept_rows

MINIMUM = 3
RECENT = 20
# Slower or faster: past the ordinary spread of the earlier runs, and enough for a person to notice.
SECONDS, SHARE, SPREADS = 5., .10, 3.
# A step is named when it took at least this much of the whole difference.
STEP_SHARE = .3
HISTORY = 200
SAMPLING = ('first', 'second')
# What the page offers for a cause, by the keys it already has: `clean` (Clean up), `normal_speed` (back to normal
# speed), `check_again` (the graphics card check). A cause without one has nothing FreeVideo can do by itself.
# Cleaning up frees video memory; it cannot stop another program's work on the card.
ACTIONS = dict(others_memory='clean', memory='clean', compatible='normal_speed', slower_method='check_again')
# Three names for a slower way of computing: a person cannot tell them apart, so one run is told one, the first that fits.
SLOWER_WAYS = ('compatible', 'slower_method', 'portable')


def _evidence(row):
    value = row.get('evidence')
    return value if isinstance(value, dict) else {}


def _number(row, name):
    value = _evidence(row).get(name)
    return value if type(value) in (int, float) else 0


def _reused(row):
    value = row.get('reused')
    return value if isinstance(value, list) else []


def _fast(row):
    return 'sage2' in str(_evidence(row).get('attention'))


def slower_ways(rows):
    """The ids of the runs that computed in a slower way than this computer can: never what is usual for it.

    Otherwise a computer that stays in compatible mode would soon find it usual, and nobody would be told. A setting of
    compatible mode always counts. The faster method, or building on this computer, counts once an earlier run of the
    kind had it: a card that never does is not slower than itself."""
    found, fast, own = set(), set(), set()
    for row in rows:
        lost = (row['key'] in fast and _evidence(row).get('attention') is not None and not _fast(row)
                or row['key'] in own and _evidence(row).get('portable') is True)
        if row.get('id') is not None and (_number(row, 'level') or lost):
            found.add(row['id'])
        if _fast(row):
            fast.add(row['key'])
        if _evidence(row).get('portable') is not True:
            own.add(row['key'])
    return found


def context(rows):
    return dict(updated=first_after_update(rows), slower=slower_ways(rows))


def left_out(row, known=None):
    """Why a run does not count as a usual one, or None."""
    known = known or {}
    if _number(row, 'retries'):
        return 'retried'
    if _evidence(row).get('resumed'):
        return 'resumed'
    if 'first' in _reused(row):
        return 'first_reused'
    if row.get('id') in known.get('slower', ()):
        return 'slower_way'
    return 'after_update' if row.get('id') in known.get('updated', ()) else None


def first_after_update(rows):
    """The ids of the first run of each version that followed another one on this computer (of any kind)."""
    found, seen = set(), set()
    for row in rows:
        build = row.get('build')
        if build is None or build in seen:
            continue
        if seen and row.get('id') is not None:
            found.add(row['id'])
        seen.add(build)
    return found


def _total(row, without=('prompt',)):
    """The run's time less the steps that are not in every run compared."""
    return row['total'] - sum(row['stages'].get(name, 0.) for name in without)


def _different(value, usual, spread):
    return max(SECONDS, SHARE * usual, SPREADS * spread) <= abs(value - usual)


def _spread(values):
    middle = median(values)
    return median(abs(value - middle) for value in values)


def causes(row, usual, known=None):
    """([{cause, steps, action?, value?}], [always]) of a run against the usual ones.

    `usual` may be empty: then only what needs no comparison is told, and nothing is `always`."""
    mine, stages = _evidence(row), row['stages']
    def middle(name):
        values = [_evidence(one)[name] for one in usual if type(_evidence(one).get(name)) in (int, float)]
        return median(values) if values else None
    def often(test):
        return bool(usual) and sum(bool(test(_evidence(one))) for one in usual) >= .6 * len(usual)
    found, always = [], []
    def add(cause, test, steps, *, value=None, heavier=False):
        if not test(mine):
            return
        if often(test) and not heavier:
            always.append(cause)
            return
        one = dict(cause=cause, steps=[step for step in steps if step in stages])
        if value is not None:
            one['value'] = value
        if cause in ACTIONS:
            one['action'] = ACTIONS[cause]
        found.append(one)
    number = lambda one, name: one.get(name) if type(one.get(name)) in (int, float) else 0
    clock = middle('clock')
    slowed = clock is not None and 0 < number(mine, 'clock') <= .9 * clock
    add('heat', lambda one: number(one, 'hot') >= .2, SAMPLING, value=mine.get('temperature'),
        heavier=number(mine, 'hot') >= 2 * (middle('hot') or 1))
    # At its power limit is where a card normally works: only a lower clock than usual with it is a cause.
    if slowed and number(mine, 'capped') >= .2 and number(mine, 'hot') < .2:
        found.append(dict(cause='power', steps=[step for step in SAMPLING if step in stages]))
    add('power_brake', lambda one: number(one, 'braked') >= .05, SAMPLING)
    add('battery', lambda one: one.get('battery') is True, STAGES[:-1])
    add('others_memory', lambda one: one.get('slow_by') == 'vram_others', SAMPLING, value=mine.get('held_gb'))
    add('others_card', lambda one: number(one, 'others') >= 10, SAMPLING, value=mine.get('others'),
        heavier=number(mine, 'others') >= 2 * (middle('others') or 100))
    add('saver', lambda one: one.get('slow_by') == 'power', SAMPLING)
    add('own_card', lambda one: number(one, 'own') >= 10, SAMPLING, value=mine.get('own'))
    add('memory', lambda one: one.get('slow_by') in ('paging', 'disk'), SAMPLING)
    if row.get('id') in (known or {}).get('updated', ()):
        found.append(dict(cause='after_update', steps=[step for step in ('load', 'first', 'second') if step in stages]))
    if number(mine, 'retries'):
        found.append(dict(cause='retried', steps=[], value=mine['retries']))
    add('compatible', lambda one: number(one, 'level') > 0, SAMPLING)
    add('portable', lambda one: one.get('portable') is True, SAMPLING)
    if usual and isinstance(mine.get('attention'), str) and not _fast(row) and sum(map(_fast, usual)) >= .6 * len(usual):
        found.append(dict(cause='slower_method', steps=[step for step in SAMPLING if step in stages], action=ACTIONS['slower_method']))
    ways = [name for name in SLOWER_WAYS if any(one['cause'] == name for one in found)]
    found = [one for one in found if one['cause'] not in ways[1:]]
    # Loaded again though it is usually still there. Not a fault; it is what the time went to.
    if mine.get('model_kept') is False and often(lambda one: one.get('model_kept') is True):
        found.append(dict(cause='model_loaded', steps=[step for step in ('load',) if step in stages]))
    if mine.get('decoder_kept') is False and often(lambda one: one.get('decoder_kept') is True):
        found.append(dict(cause='decoder_loaded', steps=[step for step in ('render',) if step in stages]))
    built = number(mine, 'built') - (middle('built') or 0)
    if usual and built >= SECONDS and not any(one['cause'] == 'after_update' for one in found):
        found.append(dict(cause='prepared', steps=[step for step in SAMPLING if step in stages], value=round(built, 1)))
    return found, always


def slower_since(rows, row, known=None):
    """{release, seconds} when this version's runs of the kind are slower than the version before's, or None.

    Both sides need MINIMUM ordinary runs, and none of the new side's may have a cause of its own."""
    mine = row.get('release')
    same = [one for one in rows if one['key'] == row['key'] and left_out(one, known) is None and one.get('release')]
    order = list(dict.fromkeys(one['release'] for one in same))
    if mine not in order or order.index(mine) == 0:
        return None
    before = [one for one in same if one['release'] == order[order.index(mine) - 1]][-RECENT:]
    after = [one for one in same if one['release'] == mine]
    after = [one for one in after if not causes(one, before, known)[0]][-RECENT:]
    if min(len(before), len(after)) < MINIMUM or not any(one is row for one in after):
        return None
    old, new = [_total(one) for one in before], [_total(one) for one in after]
    if median(new) > median(old) and _different(median(new), median(old), max(_spread(old), _spread(new))):
        return dict(release=mine, seconds=round(median(new) - median(old), 1))
    return None


def used(row):
    """What this run really used to be quick, as fixed words."""
    mine, found = _evidence(row), []
    if _number(row, 'blocks') and mine.get('ahead') is True and mine.get('model_kept') is not True:
        found.append('read_ahead')
    if mine.get('saved_while_rendering') is True:
        found.append('saved_while_rendering')
    if mine.get('model_kept') is True:
        found.append('model_kept')
    if _fast(row):
        found.append('fast_method')
    return found


def answer(rows, row):
    """The page's first screen for one run: {verdict, seconds, usual, step, steps, causes, always, waits, ...}.

    verdict: slower, faster, same, or few (too few earlier runs, or too uneven ones, to say). `step` is where most of the extra time went and is
    None when no measured step explains it."""
    known = context(rows)
    index = next((number for number, one in enumerate(rows) if one is row), len(rows))
    earlier = [one for one in rows[:index] if one['key'] == row['key']]
    usual = [one for one in earlier if left_out(one, known) is None][-RECENT:]
    result = dict(id=row.get('id'), at=row.get('at'), release=row.get('release'), kind=row['kind'], total=round(row['total'], 1),
                  runs=len(earlier) + 1, compared=len(usual), reused=_reused(row),
                  left_out=left_out(row, known), timeline=[dict(step=name, start=start, end=end) for name, start, end in row.get('timeline', [])],
                  idle=row.get('idle', []), waits=row.get('waits', []), busy=row.get('busy'), used=used(row),
                  peak_gb=_evidence(row).get('peak_gb'), card_gb=_evidence(row).get('card_gb'))
    def alone():
        return dict(result, verdict='few', seconds=None, usual=None, step=None, not_counted=[], causes=causes(row, [], known)[0], always=[],
                    since=None, steps=[dict(step=name, seconds=round(row['stages'][name], 1)) for name in STAGES if name in row['stages']])
    if len(usual) < MINIMUM:
        return alone()
    # A step an earlier result stood in for is left out on both sides; the prompt also when too few earlier runs have it.
    without = _reused(row)
    complete = [one for one in usual if 'prompt' not in _reused(one)]
    if 'prompt' not in without and len(complete) >= MINIMUM:
        usual = complete
    elif 'prompt' not in without:
        without = ['prompt', *without]
    values = [_total(one, without) for one in usual]
    mine, middle = _total(row, without), median(values)
    seconds = mine - middle
    apart = _different(mine, middle, _spread(values))
    # The earlier runs differ too much among themselves to say slower or faster, and this one is not near the usual time:
    # "as fast as usual" would not be true either.
    if not apart and _different(mine, middle, 0.):
        return alone()
    verdict = 'same' if not apart else 'slower' if seconds > 0 else 'faster'
    steps = []
    for name in STAGES:
        if name in row['stages']:
            one = dict(step=name, seconds=round(row['stages'][name], 1))
            before = [other['stages'][name] for other in usual if name in other['stages']]
            if len(before) >= MINIMUM and name not in without:
                one['usual'] = round(median(before), 1)
            steps.append(one)
    extra = {one['step']: one['seconds'] - one['usual'] for one in steps if 'usual' in one and one['step'] != 'other'}
    most = max(extra, key=extra.get, default=None)
    step = most if verdict == 'slower' and most is not None and extra[most] >= max(1., STEP_SHARE * seconds) else None
    found, always = causes(row, usual, known)
    # The causes of the slow step first, then those of the steps that also took longer.
    weight = lambda one: max((extra.get(name, 0) for name in one['steps']), default=0)
    found.sort(key=lambda one: (step not in one['steps'], -weight(one)))
    if verdict == 'slower':
        found = [one for one in found if not one['steps'] or weight(one) >= 1]
    since = slower_since(rows, row, known)
    return dict(result, verdict=verdict, seconds=round(seconds, 1), usual=round(middle, 1), step=step, not_counted=without,
                steps=steps, causes=found if verdict == 'slower' else [], always=always, since=since)


def history(rows, key):
    """Every run of a kind for the row of dots, and its summary."""
    known = context(rows)
    same = [one for one in rows if one['key'] == key]
    dots = [dict(id=one.get('id'), at=one.get('at'), release=one.get('release'), total=round(one['total'], 1),
                 counted=round(_total(one), 1), left_out=left_out(one, known)) for one in same]
    ordinary = [_total(one) for one in same if left_out(one, known) is None]
    video = sum(one['kind']['frames'] / one['kind']['fps'] for one in same)
    return dict(dots=dots[-HISTORY:], runs=len(same), video_seconds=round(video, 1), fastest=round(min(ordinary), 1) if ordinary else None,
                usual=round(median(ordinary[-RECENT:]), 1) if len(ordinary) >= MINIMUM else None)


def kinds(rows):
    """The kinds there are runs of, the latest first."""
    found = {}
    for one in rows:
        found[one['key']] = dict(key=one['key'], kind=one['kind'], runs=found.get(one['key'], {}).get('runs', 0) + 1, at=one.get('at'))
    return sorted(found.values(), key=lambda one: -(one['at'] or 0))


def page(rows, identity=None, key=None):
    """All of the page's data for one run: the one asked for, else the latest of the kind, else the latest."""
    row = next((one for one in reversed(rows) if identity is not None and one.get('id') == identity), None)
    if row is None and identity is None:
        row = next((one for one in reversed(rows) if key is None or one['key'] == key), None)
    if row is None:
        return dict(run=None, history=None, kinds=kinds(rows))
    return dict(run=answer(rows, row), history=history(rows, row['key']), kinds=kinds(rows))


def conclusion(root, output):
    """What the page says of a work's run, for its diagnostic report; None when there is no row or nothing to compare."""
    identity = '/'.join(Path(output).parent.parts[-2:])
    if not IDENTITY.fullmatch(identity):
        return None
    rows = kept_rows(root)
    row = next((one for one in reversed(rows) if one.get('id') == identity), None)
    if row is None:
        return None
    value = answer(rows, row)
    return {name: value[name] for name in ('verdict', 'seconds', 'usual', 'step', 'compared', 'not_counted', 'causes', 'always',
                                           'waits', 'since', 'left_out')}
