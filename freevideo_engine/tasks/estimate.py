"""How long a job takes once it starts, for every kind of job, from this machine's own runs.

Pure functions over job rows: no engine state, no I/O. Three sources, best first:

    planner   a video the planner's timing table knows (agent/forecast.py), times how this machine's recent
              videos of the same quality really compared with that table: their whole time, with loading,
              encoding, decoding and saving, not only the sampling the table counts
    history   the median of the last runs alike: the very same request (its shape and its words) run twice or more;
              else the same request shape; else runs of the same kind, scaled by size where a kind has one (frames
              and pixels, seconds of sound, characters to speak)
    None      nothing to go on. No number is better than a made-up one.

A run that starts right after another kind of work used the GPU (cold) pays for loading its model again; one
that follows its own kind (warm) does not. The two are kept apart as soon as both have been seen twice.

What was expected is written on the job when it is first worked out (row['eta']: wait, at, estimate, source,
planner, cold), so the next estimates learn from it and accuracy() can say how far off this machine's
estimates are.
"""
import hashlib
import math
import statistics

HISTORY = 8                 # recent runs an estimate is the median of
KEPT = 48                   # finished runs of one kind looked at, newest last
RATIO_LIMITS = (.2, 5.)     # how far this machine's own runs may move a planner time (a fresh table was seen 3x high)
WARMING = 2                 # first runs of a group after FreeVideo starts that are still loading and warming up
WARMING_BY_KIND = {'image': 4,  # a picture model takes longer to settle (measured: 83, 43, 43, 34, then 20 s)
                   'plugin_node': 0}  # a process of its own each time: no run warms the next one up

# Kinds with no guess from their other groups: another quality or pass of a video, or another plugin, takes a different
# time altogether.
OWN_TIMES = ('generate', 'plugin_node')


def warming(group):
    """How many first runs of a group (shape) after FreeVideo starts are still warming up."""
    return WARMING_BY_KIND.get(group[0], WARMING)
SPREAD_RUNS = 5             # runs alike needed before a range is given
WARM_SHARE = .45            # a video's warm start against its cold one as measured (21 s against 45-55 s): used until
                            # this machine has a warm start of its own


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def _text_length(lines):
    return sum(len(line.get('text') or '') for line in lines if isinstance(line, dict))


def shape(row):
    """(group, exact, units) of a job: runs with the same group and exact request took alike; within a group,
    time grows with units (None when the kind has no size to go by)."""
    kind, spec = row.get('kind'), row.get('spec') or {}
    if kind == 'generate':
        if spec.get('upscale_from') or 'upscale_to' in spec:
            # A saved video made larger (a second pass that names what it is made into: 1.5x with detail, fast
            # 1.5x, 4K), by that target: never in with the second pass of a preview.
            return ('upscale', spec.get('upscale_to') or ''), (), None
        if spec.get('refine_from'):
            return ('refine',), (), None
        if spec.get('video_model'):
            width, height, frames = (_number(spec.get(key)) for key in ('width', 'height', 'frames'))
            return ('generate', spec['video_model'], spec.get('base_steps')), (width, height, frames), width * height * frames if width and height and frames else None
        group = ('generate', spec.get('quality'), bool(spec.get('two_pass')), bool(spec.get('preview')))
        if spec.get('level'):       # what the person made of it, by its steps and its model
            group += tuple(spec.get(name) for name in ('base_steps', 'refine_steps', 'upscale_factor', 'step_cache', 'model_set'))
        width, height, frames = (_number(spec.get(key)) for key in ('width', 'height', 'frames'))
        exact = (width, height, frames, bool(spec.get('media')), bool(spec.get('continue_from')))
        return group, exact, width * height * frames if width and height and frames else None
    if kind == 'image':
        width, height = _number(spec.get('width')), _number(spec.get('height'))
        group = ('image', spec.get('model'), spec.get('tier'))
        exact = (width, height, len(spec.get('images') or ()), len(spec.get('people') or ()))
        return group, exact, width * height if width and height else None
    if kind == 'vlm':
        questions = [q for q in spec.get('questions') or () if isinstance(q, dict)]
        pictures = sum(len(q.get('images') or ()) + (q.get('frames') or 0 if q.get('video') else 0) for q in questions)
        return ('vlm',), (len(questions), pictures), None
    if kind == 'enhance':
        return ('enhance',), (bool(spec.get('media')),), None
    if kind == 'voice':
        return ('voice',), (), _text_length(spec.get('lines') or ()) or None
    if kind == 'voice_say' and spec.get('seconds') is None:
        return ('voice_say', 'read'), (), len(spec.get('text') or '') or None      # read aloud: as long as the text takes
    if kind == 'voice_say':
        return ('voice_say',), (), _number(spec.get('seconds'))
    if kind == 'assemble':
        return ('assemble',), (), len(spec.get('clips') or ()) or None
    if kind == 'listen':
        return ('listen', spec.get('mode')), (), None
    if kind == 'plugin_node':      # one plugin's time says nothing of another's
        return ('plugin_node', spec.get('plugin'), spec.get('node')), (), None
    return (kind,), (), None


def _request(row):
    """The very request, its shape and a digest of its words, for the kinds whose words change how long they take (a
    video, a picture); None for the others. The words themselves are not kept."""
    words = (row.get('spec') or {}).get('prompt') if row.get('kind') in ('generate', 'image') else None
    if not isinstance(words, str) or not words:
        return None
    return shape(row)[:2], hashlib.sha256(words.encode('utf-8')).hexdigest()


def took(row):
    """Seconds a finished job really ran, or None when that says nothing about the next one (it did not succeed,
    or its result came from the cache). The time the computer slept meanwhile is not in them."""
    if row.get('status') != 'succeeded':
        return None
    started, finished = _number(row.get('started_at')), _number(row.get('finished_at'))
    if started is None or finished is None or finished <= started:
        return None
    result = row.get('result')
    if isinstance(result, dict) and result.get('reused'):
        return None
    ran = finished - started - (_number(row.get('slept_seconds')) or 0)
    return ran if ran > 0 else None


def _eta(row):
    value = row.get('eta')
    return value if isinstance(value, dict) else {}


def _alike(samples, cold):
    """The values to take the median of: those that started in the same state (cold or warm) as soon as one did (a
    warm video takes half the time of a cold one: the first warm run says more than any number of cold ones), else
    all of them. A run whose state says nothing (nothing before it on the GPU, or one of the first WARMING runs of
    its group since FreeVideo started, which load and warm up its model) is left out while two others are known."""
    if cold is not None:
        same = [value for value, state in samples if state is cold]
        if same:
            return same[-HISTORY:]
    known = [value for value, state in samples if state is not None]
    if len(known) >= 2:
        return known[-HISTORY:]
    return [value for value, _ in samples][-HISTORY:]


class Estimator:
    """Estimates from one reading of the job rows; make a new one when jobs have finished since."""

    def __init__(self, rows):
        self.groups, self.kinds = {}, {}
        finished = sorted((row for row in rows if took(row) is not None), key=lambda row: row['finished_at'])
        for row in finished:
            group, exact, units = shape(row)
            cold = _eta(row).get('cold')
            # One of the first runs of its group since FreeVideo started (WARMING) loads and warms up its model: like
            # a run with nothing before it, its warmth says nothing.
            cold = cold if type(cold) is bool and not _eta(row).get('first') else None
            run = dict(seconds=took(row), exact=exact, units=units, cold=cold, planner=_number(_eta(row).get('planner')),
                   request=_request(row), first=bool(_eta(row).get('first')),
                   warmup=_eta(row).get('warmup') if type(_eta(row).get('warmup')) is int else None)
            self.groups.setdefault(group, []).append(run)
            self.kinds.setdefault(group[0], []).append(run)
        for runs in list(self.groups.values()) + list(self.kinds.values()):
            del runs[:-KEPT]

    def ratio(self, group, cold=None):
        """How this machine's recent runs of a group compared with the planner's time for them; None unseen."""
        samples = [(run['seconds'] / run['planner'], run['cold']) for run in self.groups.get(group, ())
                   if run['planner'] and run['planner'] > 0]
        if not samples:
            return None
        low, high = RATIO_LIMITS
        return min(high, max(low, statistics.median(_alike(samples, cold))))

    def estimate(self, row, planner=None, cold=None, warming=False):
        """(seconds, 'planner' | 'history' | None) for a job. planner: the planner's own time for it, if any;
        cold: whether it starts right after another kind of GPU work (None: not known).

        A video about to start warm on a machine that has never seen one start warm is estimated from cold starts
        times WARM_SHARE: its own warm starts replace that as soon as there is one.

        warming: it is one of the first runs of its group since FreeVideo started (tasks/service.py _first): its
        place among them (1 for the first), or True when not known."""
        if warming:
            # One of the first runs of its group since FreeVideo started: it loads and warms up its model, as the
            # first runs after earlier starts did. Their own times, when there are any (a 2 s video: 114 s, not 29 s).
            # The same place in the warm-up (the first run loads the model; the second is already much faster:
            # a video 101 s, then 30 s) when earlier starts said so; else every warm-up run.
            runs = self.groups.get(shape(row)[0], ())
            firsts = [run['seconds'] for run in runs if type(warming) is int and not isinstance(warming, bool)
                      and run['warmup'] == warming]
            firsts = firsts or [run['seconds'] for run in runs if run['first']]
            if firsts:
                return statistics.median(firsts[-HISTORY:]), 'history'
        value, source = self._estimate(row, planner, cold)
        if value is not None and shape(row)[0][0] == 'generate' and _never_warm(self.groups.get(shape(row)[0], ()), cold):
            value *= WARM_SHARE
        return value, source

    def _estimate(self, row, planner, cold):
        group, exact, units = shape(row)
        planner = _number(planner) if _number(planner) and planner > 0 else None
        runs = self.groups.get(group, ())
        # The very same request made again (the same words: a video's or a picture's time differs from one prompt to
        # another of the same size, steadily, by as much as half): its own runs, when it has two.
        request = _request(row)
        again = [(run['seconds'], run['cold']) for run in runs if request is not None and run['request'] == request]
        if len(again) >= 2:
            return statistics.median(_alike(again, cold)), 'history'
        same = [(run['seconds'], run['cold']) for run in runs if run['exact'] == exact and run['units'] == units]
        if len(same) >= 2:
            # This machine has made the very same request: its own times, whole, beat any table.
            return statistics.median(_alike(same, cold)), 'history'
        ratio = self.ratio(group, cold) if planner is not None else None
        if ratio is not None:
            return planner * ratio, 'planner'
        if same:
            return statistics.median(_alike(same, cold)), 'history'
        if planner is not None:
            # Nothing of this machine's to compare the planner with yet, and no run of the very same request.
            return planner, 'planner'
        if units:
            rates = [(run['seconds'] / run['units'], run['cold']) for run in runs if run['units']]
            if rates:
                return statistics.median(_alike(rates, cold)) * units, 'history'
        if group[0] in OWN_TIMES:
            return None, None
        # Nothing alike: this kind's usual time on this machine (another model or size included).
        runs = runs or self.kinds.get(group[0], ())
        if runs:
            return statistics.median(_alike([(run['seconds'], run['cold']) for run in runs], cold)), 'history'
        return None, None


def _band(values):
    """(10th, 90th) percentile of what an estimate was drawn from, when there are at least SPREAD_RUNS of them
    (fewer say too little for a range), else None."""
    values = sorted(values)
    if len(values) < SPREAD_RUNS:
        return None
    cuts = statistics.quantiles(values, n=10, method='inclusive')
    return cuts[0], cuts[-1]


def _never_warm(runs, cold):
    """A job about to start warm (right after its own kind) whose group has never been seen warm: whatever is known
    of it came from cold starts, which on a video take about twice as long."""
    return cold is False and bool(runs) and not any(run['cold'] is False for run in runs)


def spread(estimator, row, planner=None, cold=None):
    """(low, high) seconds a job may take when it has no runs of its own to go by (the very same request not run
    twice) and at least SPREAD_RUNS runs alike: the 10th to 90th percentile of what its estimate was drawn from.
    None where one number holds, and for a job about to start warm whose group was
    never seen warm (its runs are all cold ones, the wrong scale: one number is given then)."""
    group, exact, units = shape(row)
    runs = estimator.groups.get(group, ())
    if _never_warm(runs, cold):
        return None
    request = _request(row)
    if request is not None and sum(1 for run in runs if run['request'] == request) >= 2:
        return None
    planner = _number(planner) if _number(planner) and planner > 0 else None
    same = [(run['seconds'], run['cold']) for run in runs if run['exact'] == exact and run['units'] == units]
    if len(same) >= 2:
        # For a kind whose words do not change its time, the same request shape is its own runs: one number.
        return _band(_alike(same, cold)) if request is not None else None
    if planner is not None:
        samples = [(run['seconds'] / run['planner'], run['cold']) for run in runs if run['planner'] and run['planner'] > 0]
        band = _band(_alike(samples, cold)) if samples else None
        low, high = RATIO_LIMITS
        return (planner * min(high, max(low, band[0])), planner * min(high, max(low, band[1]))) if band else None
    if same:
        return None
    if units:
        rates = [(run['seconds'] / run['units'], run['cold']) for run in runs if run['units']]
        if rates:
            band = _band(_alike(rates, cold))
            return (band[0] * units, band[1] * units) if band else None
    if group[0] in OWN_TIMES:
        return None
    runs = runs or estimator.kinds.get(group[0], ())
    return _band(_alike([(run['seconds'], run['cold']) for run in runs], cold)) if runs else None


def _error(expected, real, floor=1.):
    return abs(real - expected) / max(real, floor)


def accuracy(rows):
    """How far off the recorded expectations were, over the finished jobs that have one:
    {'estimate': {kind: {count, median_error}}, 'wait': {count, median_error, median_seconds}, 'runs': [...]}.

    An error is |real - expected| / real (a real time under a second counts as one second). The wait is from when
    it was first worked out to when the job started, for jobs that had something ahead of them (with nothing
    ahead there is no wait to expect); jobs moved, set aside or held by a pause are left out, since nobody could
    have known."""
    by_kind, waits, runs = {}, [], []
    for row in sorted(rows, key=lambda r: r.get('created_at') or 0.):
        eta, real = _eta(row), took(row)
        started = _number(row.get('started_at'))
        entry = dict(id=row.get('id'), kind=shape(row)[0][0])
        expected = _number(eta.get('estimate'))
        if real is not None and expected is not None:
            entry.update(estimate_seconds=expected, real_seconds=real, estimate_error=_error(expected, real),
                         source=eta.get('source'), cold=eta.get('cold'))
            by_kind.setdefault(entry['kind'], []).append(entry['estimate_error'])
        wait, at = _number(eta.get('wait')), _number(eta.get('at'))
        ahead = type(eta.get('position')) is int and eta['position'] > 0
        if (ahead and started is not None and wait is not None and at is not None and started >= at
                and not eta.get('disturbed')):
            entry.update(wait_seconds=wait, real_wait_seconds=started - at, wait_error=_error(wait, started - at))
            waits.append(entry)
        if len(entry) > 2:
            runs.append(entry)
    return dict(
        estimate={kind: dict(count=len(values), median_error=statistics.median(values))
                  for kind, values in sorted(by_kind.items())},
        wait=dict(count=len(waits),
                  median_error=statistics.median(e['wait_error'] for e in waits) if waits else None,
                  median_seconds=statistics.median(e['real_wait_seconds'] for e in waits) if waits else None),
        runs=runs)
