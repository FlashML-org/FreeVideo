"""What the page showed when a request was sent, for the request's diagnostic report.

The page sends it with each request (extra_data.freevideo_page, app/src/core/stripLoop.ts previewMotion()): whether the
system asks for reduced motion, the frames per second its last preview reached, the preview style the person chose
(auto, loop, sheet), what it showed (loop or sheet) and why it showed a sheet (chosen, slow, alike, or none). Only these
fields are kept, checked by type and value, so nothing else the page sends reaches a report. The executor holds the
value while the run goes (during), the run folder carries it to the generation process (write, read)."""
import contextlib
import contextvars
import json
import math
from pathlib import Path

FILE = 'page.json'
CHOICES = dict(style=('auto', 'loop', 'sheet'), display=('loop', 'sheet'), reason=('chosen', 'slow', 'alike'))
_CURRENT = contextvars.ContextVar('freevideo_page', default=None)


def clean(value):
    """The known fields of a page value, or None when nothing usable is left."""
    if not isinstance(value, dict):
        return None
    row = {}
    if type(value.get('reduced_motion')) is bool:
        row['reduced_motion'] = value['reduced_motion']
    fps = value.get('preview_fps')
    if type(fps) in (int, float) and math.isfinite(fps) and 0 <= fps <= 1000:
        row['preview_fps'] = round(float(fps), 2)
    elif 'preview_fps' in value and fps is None:
        row['preview_fps'] = None
    for key, allowed in CHOICES.items():
        if value.get(key) in allowed:
            row[key] = value[key]
    if 'reason' in value and value['reason'] is None:
        row['reason'] = None
    return row or None


@contextlib.contextmanager
def during(page):
    token = _CURRENT.set(clean(page))
    try:
        yield
    finally:
        _CURRENT.reset(token)


def current():
    return _CURRENT.get()


def write(run, page=None):
    """Leave the current page value in a run folder; never stops a run."""
    page = clean(page) if page is not None else current()
    if page is None:
        return
    try:
        (Path(run) / FILE).write_text(json.dumps(page), encoding='utf-8')
    except OSError:
        pass


def read(run):
    try:
        return clean(json.loads((Path(run) / FILE).read_text(encoding='utf-8')))
    except (OSError, ValueError):
        return None


# How many parts of a canvas shot's prompt went in as written, by why (their English failed, came too late or was
# never asked): the canvas puts it in the request's metadata (freevideo_agent.metadata.prompt_as_written), which the
# run keeps in workflow.json. Only these counts reach the report, never the texts.
AS_WRITTEN_REASONS = ('failed', 'late', 'unknown')


def prompt_as_written(run):
    """{reason: count} from the run folder's workflow.json, or None."""
    try:
        metadata = json.loads((Path(run) / 'workflow.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    # Every level may be anything a caller sent: only dicts are looked into, so a report is never stopped by it.
    agent = metadata.get('freevideo_agent') if isinstance(metadata, dict) else None
    extra = agent.get('metadata') if isinstance(agent, dict) else None
    noted = extra.get('prompt_as_written') if isinstance(extra, dict) else None
    if not isinstance(noted, dict):
        return None
    counts = {key: value for key, value in noted.items()
              if key in AS_WRITTEN_REASONS and type(value) is int and 0 < value < 10000}
    return counts or None
