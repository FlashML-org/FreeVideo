"""Plugin figures for the detail page and Discover.

One public figure, heat (0-100), from signals the registry bot counts once a day and writes into the signed index;
"All plugins" sorts by it. heat_rule() is the public description, made from the same parameters the bot uses.
GitHub stars lead; the plugin's recent stars and forks add to them, and so do the computers that use it each day
once those counts exist. Every plugin, FreeVideo's own included, goes by the same rule. Text from reviews is untrusted: clean_text() is applied
by the bot before it writes a shard and again by the client before it shows one.
"""
from __future__ import annotations

import math
import re

DEFAULT_PARAMS = {
    # stars: of the plugin's own repository since it was listed; stars_recent, forks_recent: gained in the last recent_days;
    # uses: computers that use it on an average day (anonymous counts); downloads while nothing is counted yet.
    'weights': {'stars': 0.50, 'stars_recent': 0.20, 'forks_recent': 0.10, 'uses': 0.20},
    'recent_days': 30,
    'multipliers': {'compat_failed': 0.7, 'rolled_back': 0.85, 'bug_unanswered': 0.9},
    'rolled_back_at_least': 2,
    'new_days': 14, 'new_floor': 30,
}
SIGNALS = ('stars', 'stars_recent', 'forks_recent', 'uses')
TEXT_LIMIT = 2000
REVIEWS_PER_PLUGIN = 20
# Control characters (but newline and tab), bidirectional controls and zero-width characters: they can disguise text
# direction to fake a file name or a link.
HIDDEN = re.compile('[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]')


def clean_text(text, limit=TEXT_LIMIT):
    if not isinstance(text, str):
        return ''
    text = HIDDEN.sub('', text).replace('\r\n', '\n').replace('\r', '\n')
    text = re.sub(r'\n{3,}', '\n\n', text).strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


def scales(rows):
    """{signal: the 99th percentile over the plugins that have it}: the value that already counts as full."""
    out = {}
    for signal in SIGNALS:
        values = sorted(float(r[signal]) for r in rows if r.get(signal) is not None)
        out[signal] = values[min(len(values) - 1, int(len(values) * 0.99))] if values else 0.0
    return out


def _part(value, top):
    value = max(0.0, float(value or 0))
    if top <= 0:
        return 1.0 if value > 0 else 0.0
    return min(1.0, math.log1p(value) / math.log1p(top))


def heat(row, scale, params=None, *, age_days=None):
    """0-100 for one plugin. row: the signals plus compat_failed, rolled_back_30d and bug_unanswered (booleans/counts).
    A signal that is None is not known for this plugin (no counts yet, or no repository of its own): the weights of
    the signals it has are scaled up to add to one, so it is neither helped nor held back by the missing one."""
    params = params or DEFAULT_PARAMS
    weights = params['weights']
    have = [s for s in SIGNALS if row.get(s) is not None and weights.get(s, 0) > 0]
    total = sum(weights[s] for s in have)
    score = sum(weights[s] * _part(row[s], scale.get(s, 0)) for s in have) / total if total else 0.0
    multipliers = params['multipliers']
    if row.get('compat_failed'):
        score *= multipliers['compat_failed']
    if (row.get('rolled_back_30d') or 0) >= params['rolled_back_at_least']:
        score *= multipliers['rolled_back']
    if row.get('bug_unanswered'):
        score *= multipliers['bug_unanswered']
    value = round(100 * score)
    if age_days is not None and age_days < params['new_days']:
        value = max(value, params['new_floor'])
    return max(0, min(100, value))


def heat_rule(params=None):
    """The public description of heat (HEAT.md in the registry repository), from the parameters the bot uses."""
    params = params or DEFAULT_PARAMS
    w, m = params['weights'], params['multipliers']
    pct = lambda v: '%d%%' % round(100 * v)
    return '\n'.join([
        '# How heat is counted',
        '',
        '**Heat is not counted yet.** This page says how it will be; until then every plugin stands without one.',
        '',
        'Every listed plugin gets a heat from 0 to 100, counted once a day by the registry and written into the signed',
        'list. "All plugins" in FreeVideo sorts by it. FreeVideo only reads the number.',
        'FreeVideo\'s own plugins go by the same rule, with no extra weight.',
        '',
        '## Signals',
        '',
        '- GitHub stars of the plugin\'s repository, those given since it was listed: %s' % pct(w['stars']),
        '- stars gained in the last %d days: %s' % (params['recent_days'], pct(w['stars_recent'])),
        '- forks gained in the last %d days: %s' % (params['recent_days'], pct(w['forks_recent'])),
        '- computers that use the plugin on an average day, from anonymous counts: %s' % pct(w['uses']),
        '  Until these counts exist, the downloads of its versions are used instead.',
        '',
        'Each signal is scaled from 0 to 1 on a log curve, where 1 is the value the top 1% of plugins reach.',
        'A signal that is not known for a plugin is left out and the weights of the others are scaled up to add to',
        'one: a plugin that lives in a folder of a larger repository has no stars of its own, so its heat comes from how',
        'much it is used alone.',
        '',
        '## What lowers it',
        '',
        'Three things multiply the result by a number below 1. Each is looked at again every day, so heat comes back by',
        'itself once the cause is gone. When more than one applies, they multiply.',
        '',
        '- **The newest version does not work: x%s.** It failed the compatibility check on Windows, macOS or Linux with the' % m['compat_failed'],
        '  newest FreeVideo it was checked with. Versions that were not checked do not count as failed.',
        '  To clear it: publish a version that passes.',
        '- **Versions pulled back: x%s.** %d or more versions published in the last 30 days were taken down, or marked' % (m['rolled_back'], params['rolled_back_at_least']),
        '  deprecated. One does not lower it.',
        '  It clears as those versions become older than 30 days.',
        '- **A bug report without an answer: x%s.** A bug report has been open for 30 days or more and the author has not' % m['bug_unanswered'],
        '  replied to it. Any reply counts; the bug does not have to be fixed.',
        '  To clear it: reply, or close the report.',
        '',
        '## New plugins',
        '',
        'For its first %d days a plugin has a heat of at least %d, whatever the signals and the list above say.' % (params['new_days'], params['new_floor']),
        '',
        'The code will be in this repository from the day the counting starts.',
        ''])


def shard_of(plugin_id):
    import hashlib
    return hashlib.sha256(plugin_id.encode('utf-8')).hexdigest()[:2]


ROLES = ('author', 'admin', 'user')


def _who(value):
    return (isinstance(value, dict) and isinstance(value.get('id'), int) and value['id'] > 0
            and isinstance(value.get('login'), str) and value.get('role') in ROLES)


def check_detail(row):
    """Problems with one plugin's detail record (empty when fine)."""
    problems = []
    if not isinstance(row, dict) or not isinstance(row.get('id'), str):
        return ['not a detail record']
    if not isinstance(row.get('heat'), int) or not 0 <= row['heat'] <= 100:
        problems.append('heat must be 0-100')
    trend = row.get('trend', [])
    if not isinstance(trend, list) or len(trend) > 30 or not all(isinstance(v, int) and 0 <= v <= 100 for v in trend):
        problems.append('trend must be up to 30 heat values')
    reviews = row.get('reviews', [])
    if not isinstance(reviews, list) or len(reviews) > REVIEWS_PER_PLUGIN:
        problems.append('at most %d reviews' % REVIEWS_PER_PLUGIN)
        reviews = []
    for review in reviews:
        texts = [review.get('text')] + [r.get('text') for r in review.get('replies') or [] if isinstance(r, dict)]
        if not _who(review.get('by')) or any(clean_text(t) != t for t in texts):
            problems.append('review %s is not clean' % review.get('n'))
        if any(not _who(r.get('by')) or r['by']['role'] == 'user' for r in review.get('replies') or []):
            problems.append('review %s: only the author or an admin replies' % review.get('n'))
    for work in row.get('works', []) or []:
        if not _who(work.get('by')) or ('poster' in work and work['poster'] is not None
                                         and not re.fullmatch(r'[0-9a-f]{64}', str(work['poster']))):
            problems.append('work %s: posters are images inside the shard, never addresses' % work.get('discussion'))
    return problems


def check_detail_shard(name, value):
    """A details/<xx>.json shard: every record belongs in it and is clean."""
    if not re.fullmatch(r'[0-9a-f]{2}', name or '') or not isinstance(value, dict) \
            or not isinstance(value.get('plugins'), list):
        return ['not a detail shard']
    problems = []
    for row in value['plugins']:
        found = check_detail(row)
        if not found and shard_of(row['id']) != name:
            found = ['%s belongs in shard %s' % (row['id'], shard_of(row['id']))]
        problems += found
    return problems
