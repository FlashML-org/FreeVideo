"""Studio capability limits for Agent generation plans, without hardware probing."""
import json
import math
import time

from ..long_paths import io_path
from ..monitoring import save
from .reference_layout import layout, parted

# A size asked for the first time is worked out in the background in about 0.1 s. The plan that asks first
# waits for it, so it answers what the submit after it will do.
WAIT_SECONDS = 3.
SPLIT_WAIT_SECONDS = 10.  # A submission whose parts the limit decides, as on the page.

# Submissions that were split on the old assumption because the limit was not known, for the diagnostic report.
RECORD_FILE = 'length-limit-assumed.json'
RECORD_KEPT = 8
RECORD_FIELDS = ('at', 'waited_seconds', 'timed_out', 'assumed_single_seconds', 'requested_seconds', 'width', 'height', 'jobs')


def capability_table(port, spec, *, wait=0., references=None, task=None):
    """references: panel metadata rows (see capabilities.normalize_references) for a layout other than the default."""
    query = dict(width=str(spec['width']), height=str(spec['height']),
                 task=task or spec['task'], adapters='1' if spec['loras'] else '0')
    if references is not None:
        query['references'] = json.dumps(references, separators=(',', ':'))
    deadline = time.monotonic() + wait
    try:
        while True:
            table = port.capability_snapshot(query)
            if table.get('status') != 'computing' or time.monotonic() >= deadline:
                return table
            time.sleep(.05)
    except Exception:
        # The studio cache is advisory. Its failure retains the unknown-limit policy.
        return dict(status='unavailable')


# Whole seconds the planner admits in one run on the smallest supported machines (8 GB graphics with 16 GB RAM,
# 8 GB Apple silicon), over every level, for a request without references or middle frames: (pixels up to, seconds).
# No more than the 15 s assumed for an unknown limit. tests/test_agent_length.py holds the rows to the planner.
SMALLEST_SINGLE_SECONDS = ((541696, 15), (802816, 10), (1060864, 8), (1597440, 5), (2088960, 3))


def smallest_single_seconds(spec):
    """The length every supported machine makes in one run; 0 where that is not known for this kind of request."""
    media = spec.get('media') or {}
    if spec.get('fast_mode') or spec.get('continue_from') or media.get('references') or media.get('middle'):
        return 0  # Their size on the card follows the material, so the machine's own limit is the only answer.
    pixels = spec['width'] * spec['height']
    return next((seconds for most, seconds in SMALLEST_SINGLE_SECONDS if pixels <= most), 0)


def limit_decides_parts(spec):
    """Whether some supported machine could need this request in more than one part."""
    return (spec['seconds'] > smallest_single_seconds(spec)
            or ('block_seconds' in spec and not spec.get('single')))


def assumed_records(root):
    """The stored records, oldest first, as numbers and a flag only; none when the file is missing or unreadable."""
    try:
        rows = json.loads(io_path(root / RECORD_FILE).read_text(encoding='utf-8'))['records']
        return [{k: row[k] for k in RECORD_FIELDS if type(row.get(k)) in (int, float, bool) and math.isfinite(row[k])}
                for row in rows[-RECORD_KEPT:]]
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return []


def record_assumed(root, row):
    try:
        save(root / RECORD_FILE, dict(records=(assumed_records(root) + [row])[-RECORD_KEPT:]), plain_paths=False)
    except Exception:
        pass  # A record that cannot be written never fails a submission.


def single_frame_limit(spec, *, port=None, table=None):
    """Frame limit for this normalized size/sampling/task; unknown keeps the 15 s default.

    A submitted spec pins even an unknown limit: a later cache refresh must not
    change the accepted canvas or number of parts. Old receipts also keep their
    unknown limit when no capability source is supplied.
    """
    if 'single_max_frames' in spec:
        return spec['single_max_frames']
    if table is None:
        started = time.monotonic()
        wait, deadline = WAIT_SECONDS, getattr(port, 'split_deadline', None)
        if deadline is not None and limit_decides_parts(spec):
            wait = max(wait, deadline - started)
        # With what the references are: a long reference video leaves room for a shorter video than a picture does.
        task, references = (layout(port, spec) if port is not None else None) or (None, None)
        table = capability_table(port, spec, wait=wait, task=task, references=references) if port is not None else {}
        note = getattr(port, 'unknown', None)
        if note is not None and table.get('status') != 'ready' and limit_decides_parts(spec):
            note(time.monotonic() - started, table.get('status') == 'computing')
        limit, parts = _row_limit(spec, table), parted(spec) if port is not None else None
        if limit is not None and parts is not None and not _one_run(spec, limit):
            wait = WAIT_SECONDS if deadline is None else max(WAIT_SECONDS, deadline - time.monotonic())
            fuller = capability_table(port, spec, wait=wait, task=parts[0], references=parts[1])
            return _row_limit(spec, fuller) or limit
        return limit
    return _row_limit(spec, table)


def _one_run(spec, limit):
    from ..chain_plan import PlanError, plan
    from .spec import plan_options
    try:
        return plan(spec['seconds'], max_frames=limit, **plan_options(spec))['single']
    except PlanError:       # the request's own checks name the length
        return False


def _row_limit(spec, table):
    """The frame limit a capability table has for this size and level; None where it has none."""
    if table.get('status') != 'ready':
        return None
    tiers = table.get('tiers', {})
    # The fastest level has its own rows; a machine it is not listed for has none (unknown limit).
    tier = (table.get('fast_mode') or {}) if spec.get('fast_mode') else tiers.get(spec['quality'])
    if tier is None:
        # The same plan with the same step cache first. A cache keeps the length a
        # card fits (the planner drops a first-block cache that does not fit),
        # so the same plan with another cache is the next best row.
        same = [row for row in tiers.values()
                if row.get('steps') == spec['base_steps'] and row.get('two_pass') == spec['two_pass']
                and (not spec['two_pass'] or spec['refine_steps'] == 3)]
        tier = next((row for row in same if row.get('step_cache') == spec.get('step_cache')
                            and row.get('upscale', 2) == spec.get('upscale_factor', 2)),
                    same[0] if same else {})
        if not tier and spec.get('level'):
            # A level of the person's own is on no list: what the shortest of those with as many passes makes, it makes too.
            near = [row['max_frames'] for row in tiers.values() if row.get('two_pass') == spec['two_pass'] and isinstance(row.get('max_frames'), list)]
            tier = dict(max_frames=[min((said for said in one if type(said) is int and said > 0), default=0) for one in zip(*near)]) if near else {}
    index = next((i for i, row in enumerate(table.get('sizes', []))
                  if (row['width'], row['height']) == (spec['width'], spec['height'])), None)
    if index is None:
        return None
    maxima = tier.get('max_frames', [])
    limit = maxima[index] if isinstance(maxima, list) and index < len(maxima) else None
    return limit if type(limit) is int and limit > 0 else None
