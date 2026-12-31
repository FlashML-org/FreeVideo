"""What a video waited for before a graphics card took it, for its own report.

The queue says at each of its passes why a run is not started; the time until the next pass goes to that reason."""
from contextlib import contextmanager
import contextvars
import math

REASONS = (
    'starting',         # no pass has looked at it yet
    'cards_busy',       # every card it can use makes another video
    'its_card',         # tried again on the card it began on, which is busy while another is free
    'no_card',          # every card it can use is left to other programs, or has stopped
    'memory',           # a card is free; the computer's memory is not enough for one more video
    'alone',            # a card is free; this video, or one being made, does not share the computer with another
    'earlier_part',     # the part before it of the same video
    'turn',             # a video before it goes first
    'paused',           # the person paused the queue
    'rewrite',          # queued prompts are being rewritten
    'other_work',       # a picture, or the language model, has the card
    'not_known',        # a card is free and nothing above holds it: free memory could not be read
)
FIGURES = ('needed_bytes', 'free_bytes')
_WAITED = contextvars.ContextVar('freevideo_waited', default=None)


class WaitLog:
    """The times of one run. The caller holds the queue's lock; `at` is a monotonic clock."""

    def __init__(self, at):
        self.rows, self.open = {}, ('starting', at)

    def note(self, reason, at, **figures):
        """From now on it waits for `reason`."""
        self.close(at)
        self.open = reason, at
        self.rows.setdefault(reason, dict(seconds=0.)).update(figures)

    def close(self, at):
        """It waits no longer (its card took it)."""
        if self.open is not None:
            reason, since = self.open
            self.rows.setdefault(reason, dict(seconds=0.))['seconds'] += max(0., at - since)
            self.open = None

    def read(self, cards):
        """{seconds, cards, reasons: [{reason, seconds, ...}]}, the longest first."""
        rows = [dict(row, reason=reason, seconds=round(row['seconds'], 1)) for reason, row in self.rows.items() if row['seconds'] >= .05]
        rows.sort(key=lambda row: -row['seconds'])
        return dict(seconds=round(sum(row['seconds'] for row in self.rows.values()), 1), cards=cards, reasons=rows)


@contextmanager
def during(waited):
    """While the block runs, current() is `waited`: what the video made in it had waited for."""
    held = _WAITED.set(clean(waited))
    try:
        yield
    finally:
        _WAITED.reset(held)


def current():
    return _WAITED.get()


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) and 0 <= value < 1e15 else None


def clean(value):
    """Only the known names and numbers of a record, or None."""
    if not isinstance(value, dict) or (seconds := _number(value.get('seconds'))) is None:
        return None
    out, listed = dict(seconds=seconds, reasons=[]), value.get('reasons')
    if type(value.get('cards')) is int and 0 < value['cards'] <= 64:
        out['cards'] = value['cards']
    for row in listed[:len(REASONS)] if isinstance(listed, list) else ():
        if isinstance(row, dict) and row.get('reason') in REASONS and _number(row.get('seconds')) is not None:
            out['reasons'].append(dict(reason=row['reason'], **{key: row[key] for key in ('seconds', *FIGURES) if _number(row.get(key)) is not None}))
    return out
