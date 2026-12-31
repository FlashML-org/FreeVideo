"""Durable production decisions, without storage, clocks, queues or model calls.

Mutators are atomic in memory and increment revision once per actual change.
Persist their state before executing advance()'s actions. The executor must
atomically deduplicate *all* actions by ref (including cancellation tombstones)
and supply its authoritative children snapshot when recovering. Missing children
cause the same saved submit/join to be replayed, never a new take.
Paused attempts retain cancellation receipts across resume; their replacements
keep the take and seed but use a new, durably reserved submission ref.
"""
from copy import deepcopy
import hashlib
import json
import math
import pickle
import re

from . import drama, spec
from .schema import MAX_BATCH

ACTIVE = ('waiting', 'queued', 'running', 'cancelling')
TERMINAL = ('succeeded', 'failed', 'cancelled', 'interrupted')
ACTORS = ('agent', 'builtin', 'user')
MAX_NAME = 120      # letters of a joined video's name (a job's label)
CHANGES = ('action', 'lines', 'camera', 'framing', 'prompt', 'seconds', 'continue')
# What the page may also change from the words on a shot's card: the cuts of a shot written as cuts (None: no cuts any more).
USER_CHANGES = CHANGES + ('cuts',)
NEXT = {
    'invalid_screenplay': 'Fix every listed problem and retry the request.',
    'unknown_shot': 'Use a shot id from the production view.',
    'unknown_take': 'Use a take number from this shot in the production view.',
    'take_not_ready': 'Choose a succeeded, non-stale take, or reshoot this shot.',
    'chosen_by_user': 'Leave this shot unchanged; only the user may change it.',
    'not_ready': 'Resolve each listed shot, then retry finish.',
    'nothing_to_cancel': 'Choose completed takes, reshoot a shot, or finish the production.',
    'not_allowed': 'Only the user may stop or continue a production.',
    'already_ended': 'Use an unfinished, uncancelled production.',
    'stopped_by_user': 'Wait until the user continues the production.',
}


class ProductionError(ValueError):
    """Stable machine code plus an English explanation and actionable next step."""
    def __init__(self, code, message, *, details=None, problems=None):
        self.code, self.message, self.next = code, message, NEXT[code]
        self.details = details if details is not None else {}
        self.problems = problems if problems is not None else []
        super().__init__(message)


def copied(value):
    """A deep copy of a film's record, which is plain data: over four times as fast as deepcopy, and every step of a film
    copies the whole of it several times."""
    return pickle.loads(pickle.dumps(value, pickle.HIGHEST_PROTOCOL))


def _invalid(problems):
    if problems:
        raise ProductionError('invalid_screenplay', problems[0]['message'], problems=problems,
                              details={'problems': problems})


def _count(value, path, problems):
    if type(value) is not int or not 1 <= value <= MAX_BATCH:
        problems.append(dict(path=path, message='must be an integer from 1 to %d' % MAX_BATCH))
        return False
    return True


def _json(value, problems):
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError, OverflowError):
        problems.append(dict(path='', message='must contain only finite JSON values'))


def _compiled(play, shot):
    # The pure route has no enhance job: an idea is literal action text.
    shot = deepcopy(shot)
    if not shot.get('action') and not shot.get('prompt'):
        shot['action'] = shot.get('idea', '')
    return drama.prompt(*_english(play, shot))


def _english(play, shot):
    """The prompt is written in English: the screenplay's texts as put into English when the film started
    (prompt_english; Productions.start asks the local model), the words said as written. Only looked up here."""
    from ..prompt_english import in_english
    return in_english(play, shot)


# What a screenplay shot and a line may say; anything else would be ignored without a word.
SHOT_FIELDS = ('id', 'seconds', 'action', 'idea', 'prompt', 'camera', 'framing', 'sound', 'music', 'takes', 'seed',
               'continue', 'first', 'references', 'cast', 'lines', 'cuts', 'continuity', 'scene', 'blocking')
LINE_FIELDS = ('who', 'line', 'how', 'language')


def _rule(row):
    """A screenplay problem as a rule about its field; the pointer already travels in path.

    A leading pointer in the text would read as a local path once paths are removed."""
    if isinstance(row.get('allowed'), str):
        rule = row['allowed']
        return rule if rule.startswith('must') else 'must be ' + rule
    return re.sub(r'^/\S*\s+', '', row['message']) if isinstance(row.get('message'), str) else 'is not valid'


def _fields(play, problems):
    for i, shot in enumerate(play.get('shots') or [] if isinstance(play, dict) else []):
        if not isinstance(shot, dict):
            continue
        rows = [('/screenplay/shots/%d/' % i, key, SHOT_FIELDS) for key in shot if key not in SHOT_FIELDS]
        for j, line in enumerate(shot.get('lines') if isinstance(shot.get('lines'), list) else []):
            if isinstance(line, dict):
                rows += [('/screenplay/shots/%d/lines/%d/' % (i, j), key, LINE_FIELDS)
                         for key in line if key not in LINE_FIELDS]
        for prefix, key, known in rows:
            name = str(key).replace('~', '~0').replace('/', '~1')
            problems.append(dict(path=prefix + name, message='is not a field here; use ' + ', '.join(known)))


def plan(request, *, fields=True, single_seconds=math.inf):
    """Return {'request': normalized copy, 'preview': {'shots': [...], 'total': N}}.

    fields=False rechecks a saved screenplay, which may predate the rules for unknown fields and short names."""
    problems = []
    if not isinstance(request, dict):
        _invalid([dict(path='', message='A production request must be an object')])
    _json(request, problems)
    play = deepcopy(request.get('screenplay'))
    play_ok = True
    try:
        drama.check(play, single_seconds, new=fields)
    except drama.Screenplay as error:
        play_ok = False
        problems.extend(dict(path='/screenplay' + p['path'], message=_rule(p)) for p in error.problems)
    if fields:
        _fields(play, problems)
    director = request.get('director', 'agent')
    if director not in ('agent', 'builtin'):
        problems.append(dict(path='/director', message='must be "agent" or "builtin"'))
    # The built-in director judges takes as they arrive and withdraws the rest once one is chosen, so two cost little.
    count = request.get('takes_per_shot', 2 if director == 'builtin' else 1)
    count_ok = _count(count, '/takes_per_shot', problems)
    rows = play.get('shots', []) if isinstance(play, dict) else []
    total = 0
    if isinstance(rows, list):
        for i, shot in enumerate(rows):
            if not isinstance(shot, dict):
                continue
            n = shot.get('takes', count if count_ok else 0)
            if type(n) is int and 1 <= n <= MAX_BATCH:
                total += n
                if type(shot.get('seed')) is int and shot['seed'] + n > spec.MAX_SEED:
                    problems.append(dict(path='/screenplay/shots/%d/seed' % i,
                                         message='seed plus the take number exceeds the maximum seed'))
    if total > MAX_BATCH:
        problems.append(dict(path='/screenplay/shots', message='The total number of takes must be at most %d' % MAX_BATCH))
    preview = []
    if play_ok:
        for i, shot in enumerate(rows):
            text = _compiled(play, shot)
            label = '%s · %s' % (play.get('title') or 'drama', shot['id'])
            for value, path, limit in ((text, '/screenplay/shots/%d/prompt' % i, None),
                                       (label, '/screenplay/title', 120)):
                try:
                    spec._text(value, path, limit)
                except spec.SpecError as error:
                    problems.extend(error.errors)
            preview.append(dict(id=shot['id'], continues=shot.get('continue', False),
                                takes=shot.get('takes', count), prompt=text))
    _invalid(problems)
    notice = {}
    if play_ok and play.get('music'):
        notice['notice'] = ('screenplay.music is not written into the shots. Music for the whole film is composed or '
                            'provided as an audio file, imported, and laid on one sound track after the cut is joined.')
    return dict(request=dict(screenplay=play, takes_per_shot=count, director=director),
                preview=dict(shots=preview, total=total, **notice))


def corrected_prompt(play, shot, note=None):
    """Compile a per-generation correction without changing the screenplay."""
    if not note:
        return _compiled(play, shot)
    correction = 'Correction for this take: ' + note
    if shot.get('prompt'):
        text = shot['prompt']
        # Insert at the end of the visual section, before either audio section.
        visual = re.search(r'(?m)^\s*integrated_multimodal_description\s*:', text)
        start = visual.end() if visual else 0
        end = re.search(r'(?m)^\s*(?:overall_soundscape|non_diegetic_music)\s*:', text[start:])
        stop = start + end.start() if end else len(text)
        return text[:stop].rstrip() + ' ' + correction + ('\n\n' + text[stop:].lstrip() if end else '')
    shot = deepcopy(shot)
    # A unique marker prevents cast name expansion from rewriting the note.
    marker = '\x00'
    shot['action'] = (shot.get('action') or shot.get('idea') or '').rstrip()
    play, shot = _english(play, shot)
    # A shot written as cuts says what happens in its cuts only.
    shown = shot['cuts'][-1] if shot.get('cuts') else shot
    shown['action'] = ((shown.get('action') or '').rstrip() + ' ' + marker).lstrip(' ')
    return drama.prompt(play, shot).replace(marker, correction)


def _actor(by):
    if by not in ACTORS:
        _invalid([dict(path='/by', message='must be "agent", "builtin" or "user"')])


def _editable(state, by):
    _actor(by)
    if state.get('paused') and by != 'user':
        raise ProductionError('stopped_by_user',
                              'The user stopped this film. It cannot be changed until the user continues.')


def _pause_guard(state, by):
    if by != 'user':
        raise ProductionError('not_allowed', 'Only the user may stop or continue this film.')
    if state['cancelled'] or state['status'] == 'finished':
        raise ProductionError('already_ended', 'This film has already ended.')


def _optional_text(value, path):
    if value is not None:
        try:
            spec._text(value, path)
        except spec.SpecError as error:
            _invalid(error.errors)


def _decision(state, now, by, action, shot=None, take=None, reason=None):
    state['decisions'].append(dict(at=now, by=by, action=action, shot=shot, take=take, reason=reason))


def _shot(state, identity):
    for row in state['shots']:
        if row['id'] == identity:
            return row
    raise ProductionError('unknown_shot', 'The shot does not exist.', details={'shot': identity})


def _take(shot, number):
    for row in shot['takes']:
        if type(number) is int and row['take'] == number:
            return row
    raise ProductionError('unknown_take', 'The take does not exist in this shot.',
                          details={'shot': shot['id'], 'take': number})


def _chosen(shot):
    return next((t for t in shot['takes'] if t['take'] == shot['chosen']
                 and t['state'] == 'succeeded' and not t['stale']), None)


def _parent(state, shot):
    if shot['continues']:
        return _chosen(state['shots'][shot['index'] - 2])
    return None


def _guard(shot, by):
    if shot['chosen_by'] == 'user' and by != 'user':
        raise ProductionError('chosen_by_user', 'This shot was chosen by the user.', details={'shot': shot['id']})


def _reserve(state, shot, jobs):
    """Assign a generation's durable refs without ever reusing an issued ref."""
    shot['generation'] += 1
    for number, take in enumerate(jobs, shot['next_take']):
        seed = shot['base_seed'] + 1000 * shot['generation'] + number
        if seed > spec.MAX_SEED:
            _invalid([dict(path='/seed', message='This generation exceeds the maximum seed')])
        ref = '%s:s%d:g%d:t%d' % (state['id'], shot['index'], shot['generation'], number)
        take.update(take=number, job=ref, generation=shot['generation'], seed=seed)
        take['spec'].update(ref=ref, seed=seed)
        take['spec']['metadata']['take'] = number
    shot['next_take'] += len(jobs)


def _schedule(state, shot, count, by, note=None, *, automatic=False):
    """Save immutable templates; automatic reconnects reserve refs at advance()."""
    source = state['screenplay']['shots'][shot['index'] - 1]
    text = corrected_prompt(state['screenplay'], source, note)
    try:
        spec._text(text, '/prompt')
    except spec.SpecError as error:
        _invalid(error.errors)
    jobs = []
    for _ in range(count):
        job = drama.shot_job(state['screenplay'], source, shot['index'] - 1, None)
        job.update(prompt=text, metadata=dict(drama=state['id'], shot=shot['id']))
        job.pop('media', None)
        if job['project'] is None:
            job.pop('project')
        media = {}
        if source.get('first') is not None and not shot['continues']:
            media['first'] = deepcopy(source['first'])
        if source.get('references'):
            media['references'] = deepcopy(source['references'])
        if media:
            job['media'] = media
        jobs.append(dict(take=None, job=None, generation=None, seed=None, state='queued', automatic=automatic,
                         stale=False, continues_take=None, note=note, by=by, library_id=None, seconds=None,
                         cancel_requested=False, error=None, spec=job,
                         **({'opens_take': shot['opens_from']} if shot.get('opens_from') else {})))
    if not automatic:
        _reserve(state, shot, jobs)
    shot['pending'].append(jobs)


def _launch_ready(state, now, *, automatic=False):
    if state['cancelled'] or state.get('paused'):
        return
    for shot in state['shots']:
        parent = _parent(state, shot)
        if shot['continues'] and parent is None:
            continue
        waiting = []
        for generation in shot['pending']:
            if generation[0].get('automatic') and not automatic:
                waiting.append(generation)
                continue
            if generation[0]['job'] is None:
                _reserve(state, shot, generation)
            for take in generation:
                if parent:
                    take['continues_take'] = parent['job']
                    take['spec']['continue_from'] = {'ref': parent['job']}
                shot['takes'].append(take)
                _decision(state, now, take['by'], 'shot', shot['id'], take['take'])
        shot['pending'] = waiting


def _usable(shot):
    # A cancellation may already have reached the executor; never withdraw it.
    # A success that wins that race remains usable, regardless of the request.
    return any(not t['stale'] and (t['state'] == 'succeeded' or
               (t['state'] in ACTIVE + ('paused',) and not t['cancel_requested'])) for t in shot['takes'])


def _bound(take):
    """The take of the shot before that this take starts from: the one it continues, or (in a shot made a new shot
    from the last frame of the shot before) the one whose last frame it opens with."""
    return take['continues_take'] or take.get('opens_take')


def _remember(shot):
    chosen = next((t for t in shot['takes'] if t['take'] == shot['chosen']), None)
    if chosen and _bound(chosen):
        shot.setdefault('choices', {})[_bound(chosen)] = dict(take=chosen['take'], by=shot['chosen_by'])


def _drop_automatic(shot):
    shot['pending'] = [g for g in shot['pending'] if not g[0].get('automatic')]


def _reconnect(state, shot):
    """Derive validity and restore the choice made under this exact parent job.

    A shot that was made a new shot from the last frame of the shot before (opens_from) keeps that bond: its takes,
    the earlier continuing ones too, stand while the shot before keeps the take they start from."""
    if not shot['continues'] and not shot.get('opens_from'):
        return
    _remember(shot)
    parent = _parent(state, shot) if shot['continues'] else _chosen(state['shots'][shot['index'] - 2])
    for take in shot['takes']:
        take['stale'] = bool(_bound(take) and (parent is None or _bound(take) != parent['job']))
        if take['stale'] and take['state'] in ACTIVE + ('paused',):
            take['cancel_requested'] = True
    if not _chosen(shot):
        shot['chosen'] = shot['chosen_by'] = shot['pieces'] = None
        choice = shot.get('choices', {}).get(parent['job']) if parent else None
        if choice:
            take = _take(shot, choice['take'])
            if take['state'] == 'succeeded' and not take['stale']:
                shot['chosen'], shot['chosen_by'] = take['take'], choice['by']
                shot['pieces'] = None
    if _usable(shot):
        _drop_automatic(shot)


def _reopen(state, shot):
    """A shot that opens with the last frame of the shot before follows that shot's chosen take: what is filmed of it from
    now on opens with that take's last frame. Automatic takes not sent yet that would open with another are dropped."""
    source = state['screenplay']['shots'][shot['index'] - 1]
    problem, previous = _opening_problem(state, shot, source)
    if problem is None and shot['opens_from'] != previous['job']:
        _open_from_previous(state, shot, source)
    shot['pending'] = [g for g in shot['pending']
                       if not g[0].get('automatic') or problem is None and g[0].get('opens_take') == shot['opens_from']]
    return problem is None


def _reconnect_after(state, shot, by, now, cascade):
    for child in state['shots'][shot['index']:]:
        if not child['continues'] and not child.get('opens_from'):
            break
        _reconnect(state, child)
        if not child['continues'] and not _reopen(state, child):
            continue  # The shot before is filmed again first; choosing its take comes back here.
        if not cascade:
            _drop_automatic(child)
        elif child['takes'] and not _usable(child) and not child['pending']:
            # No bound takes means there is nothing to reconnect (for example,
            # the user cancelled the original, still-unstarted generation).
            _schedule(state, child, child['default_takes'], by, automatic=True)
            _decision(state, now, by, 'restale', child['id'], reason='The preceding chosen take changed.')


def _refresh(state):
    for shot in state['shots']:
        _reconnect(state, shot)
        usable = [t for t in shot['takes'] if not t['stale']]
        if _chosen(shot):
            shot['state'] = 'chosen'
        elif any(t['state'] in ACTIVE and not t['cancel_requested'] for t in usable):
            shot['state'] = 'shooting'
        elif any(t['state'] == 'succeeded' for t in usable):
            shot['state'] = 'needs_choice'
        elif any(t['state'] == 'paused' and not t['cancel_requested'] for t in usable):
            shot['state'] = 'paused'
        elif shot['pending']:
            shot['state'] = 'waiting' if shot['continues'] and _parent(state, shot) is None else 'shooting'
        else:
            shot['state'] = 'failed'
    last = _last_joined(state)
    if (last and state['current_join'] is None and not state['cancelled'] and not state.get('paused') and not _missing(state)
            and not _filming(state) and _as_joined(state, last)):
        state['current_join'] = last['ref']  # Changed and changed back, or another take was filmed and not used: as it was joined.
    current = next((j for j in state['joins'] if j['ref'] == state['current_join']), None)
    if state['cancelled']:
        state['status'] = 'cancelled'
    elif state.get('paused'):
        state['status'] = 'paused'
    elif current and current['state'] in ACTIVE:
        state['status'] = 'joining'
    elif current and current['state'] == 'succeeded':
        state['status'] = 'finished'
    elif any(s['state'] == 'shooting' for s in state['shots']) or any(
             t['state'] in ACTIVE and not t['stale'] and not t['cancel_requested']
             for s in state['shots'] for t in s['takes']):
        state['status'] = 'shooting'
    elif all(_chosen(s) for s in state['shots']):
        state['status'] = 'ready'
    else:
        state['status'] = 'needs_choice'


def _commit(state, draft, now):
    _refresh(draft)
    if draft != state:
        draft['revision'] = state['revision'] + 1
        draft['updated_at'] = now
        state.clear()
        state.update(draft)


def new(identity, request, *, now, single_seconds=math.inf):
    """Create a JSON receipt. Shot indices start at 1; generations start at 0."""
    request = plan(request, single_seconds=single_seconds)['request']
    if not isinstance(identity, str) or not spec.SLUG.fullmatch(identity):
        _invalid([dict(path='/id', message='Production id must be a unique short name')])
    state = dict(version=1, id=identity, title=request['screenplay'].get('title'), revision=1,
                 status='shooting', director=request['director'], created_at=now, updated_at=now,
                 screenplay=request['screenplay'], takes_per_shot=request['takes_per_shot'], shots=[],
                 decisions=[], outputs=[], joins=[], current_join=None, cancelled=False, paused=None)
    base = int.from_bytes(hashlib.sha256(identity.encode('utf-8')).digest()[:4], 'big')
    _decision(state, now, request['director'], 'started')
    for i, source in enumerate(state['screenplay']['shots'], 1):
        shot = dict(id=source['id'], index=i, continues=source.get('continue', False), state='waiting',
                    chosen=None, chosen_by=None, choices={}, takes=[], pending=[], generation=-1, next_take=1,
                    default_takes=source.get('takes', state['takes_per_shot']), base_seed=source.get('seed', base))
        state['shots'].append(shot)
        _schedule(state, shot, shot['default_takes'], request['director'])
    _launch_ready(state, now)
    _refresh(state)
    return state


def _observe(row, child):
    if row['state'] in TERMINAL or child is None:
        return
    status = child.get('status')
    if status not in ACTIVE + TERMINAL:
        return
    row['state'] = status
    if status in TERMINAL:
        # Whitelist result data: no filesystem path can leak from a job result.
        result = child.get('result') or {}
        library = result.get('library_id')
        row['library_id'] = library if isinstance(library, str) and spec.LIBRARY_ID.fullmatch(library) else None
        seconds = result.get('seconds')
        row['seconds'] = seconds if type(seconds) in (int, float) and math.isfinite(seconds) and seconds >= 0 else None
        row['error'] = deepcopy(child.get('error'))
        if status == 'cancelled' and child.get('by') == 'user' and not row.get('cancel_requested'):
            row['halted_by'] = 'user'  # Stopped on the page: nobody films it again unasked.


def _since_joined(state):
    """The decisions made since the film was last joined."""
    last = max((i for i, row in enumerate(state['decisions']) if row['action'] == 'finished'), default=-1)
    return state['decisions'][last + 1:]


def left_to_user(state):
    """Whether the film was joined before and the user has changed takes since. They may still change more, and join it
    again themselves: neither an assistant nor the built-in director is told to."""
    return bool(state['outputs']) and any(row['by'] == 'user' and row['action'] in ('chosen', 'reshoot') for row in _since_joined(state))


def _settle(state, now):
    """After the user changed a joined film: a later shot filmed again only because of that takes its first new take.
    No assistant may be there to choose it, and the film would wait for ever; the user can choose another. The built-in
    director looks at the takes and chooses itself."""
    if state['director'] == 'builtin' or state['cancelled'] or state.get('paused') or not left_to_user(state):
        return
    for shot in state['shots']:
        usable = [t for t in shot['takes'] if not t['stale'] and not t['cancel_requested']]
        if _chosen(shot) or shot['pending'] or any(t['state'] in ACTIVE + ('paused',) for t in usable):
            continue
        take = next((t for t in usable if t['state'] == 'succeeded' and t.get('automatic')), None)
        if take:
            shot['chosen'], shot['chosen_by'], shot['pieces'] = take['take'], 'builtin', None
            _decision(state, now, 'builtin', 'chosen', shot['id'], take['take'], 'The shot was filmed again after the shot before it changed.')
            _refresh(state)
            _reconnect_after(state, shot, 'user', now, True)


def advance(state, children, *, now):
    """Observe children, update the receipt, and return replayable executor actions."""
    draft = copied(state)
    for shot in draft['shots']:
        for take in shot['takes']:
            for stopped in take.get('stopped', []):
                _observe(stopped, children.get(stopped['job']))
            if take.get('stopped') and take['job'] == take['stopped'][-1]['job']:
                stopped = take['stopped'][-1]
                # A success can win the cancellation race; other outcomes of a
                # stopped attempt never turn the take into a failed generation.
                if stopped['state'] == 'succeeded':
                    for key in ('state', 'library_id', 'seconds', 'error'):
                        take[key] = deepcopy(stopped[key])
            else:
                _observe(take, children.get(take['job']))
    for join in draft['joins']:
        previous = join['state']
        _observe(join, children.get(join['ref']))
        if previous != 'succeeded' and join['state'] == 'succeeded':
            draft['outputs'].append(dict(revision=join['revision'], job=join['ref'],
                                         library_id=join['library_id'], seconds=join['seconds']))
            _decision(draft, now, join['by'], 'finished')
    _refresh(draft)
    _settle(draft, now)
    _launch_ready(draft, now, automatic=True)
    _commit(state, draft, now)
    actions = []
    for shot in state['shots']:
        for take in shot['takes']:
            for stopped in take.get('stopped', []):
                if stopped['state'] in ACTIVE:
                    actions.append({'cancel': stopped['job']})
            if take['state'] in TERMINAL + ('paused',):
                continue
            if take['cancel_requested'] or state.get('paused'):
                actions.append({'cancel': take['job']})
            elif take['job'] not in children:
                actions.append({'submit': deepcopy(take['spec'])})
    for join in state['joins']:
        if join['state'] not in ACTIVE:
            continue
        if join.get('cancel_requested'):
            actions.append({'cancel': join['ref']})
        elif not state.get('paused') and join['ref'] not in children:
            actions.append({'join': {key: deepcopy(join[key]) for key in ('ref', 'takes', 'transition', 'pieces', 'name') if key in join}})
    return actions


def pause(state, *, by, now):
    """Suspend unfinished takes, retaining their old refs for cancellation replay."""
    _pause_guard(state, by)
    if state.get('paused'):
        return
    draft = copied(state)
    draft['paused'] = dict(at=now, by=by)
    for shot in draft['shots']:
        for take in shot['takes']:
            if (take['state'] in ('waiting', 'queued', 'running') and
                    not take['stale'] and not take['cancel_requested']):
                # Keep executor outcomes separate from the logical take. The
                # take's cancel_requested remains reserved for other causes.
                stopped = {key: deepcopy(take[key]) for key in ('job', 'state', 'library_id', 'seconds', 'error')}
                take.setdefault('stopped', []).append(stopped)
                take['state'] = 'paused'
    _decision(draft, now, by, 'paused')
    _commit(state, draft, now)


def resume(state, *, by, now):
    """Retry only stop-suspended takes, without consuming a take or generation."""
    _pause_guard(state, by)
    if not state.get('paused'):
        return
    draft = copied(state)
    draft['paused'] = None
    _refresh(draft)
    for shot in draft['shots']:
        for take in shot['takes']:
            if take['state'] != 'paused' or take['stale'] or take['cancel_requested']:
                continue
            ref = '%s:s%d:g%d:t%d:a%d' % (draft['id'], shot['index'], take['generation'],
                                         take['take'], len(take['stopped']) + 1)
            take.update(job=ref, state='queued', library_id=None, seconds=None, error=None)
            take['spec']['ref'] = ref
    _decision(draft, now, by, 'resumed')
    _launch_ready(draft, now)
    _commit(state, draft, now)


def _withdraw_others(row, chosen):
    """Stop the shot's other unfinished takes and unsent manual batches once one is chosen.

    Finished takes stay, so the choice can still change; automatic reconnects are not ours to drop. One the user asked
    for goes on: they may put a take in the film while the next one is filmed, and an assistant's choice does not stop it.
    """
    def asked(take):
        return take.get('by') == 'user' and not take.get('automatic')
    for other in row['takes']:
        if other['take'] == chosen or other['stale'] or other['cancel_requested'] or asked(other):
            continue
        if other['state'] == 'paused':
            other['state'] = 'cancelled'
            other['cancel_requested'] = True
        elif other['state'] in ACTIVE:
            other['cancel_requested'] = True
    row['pending'] = [g for g in row['pending'] if g[0].get('automatic') or asked(g[0])]


def _kept_parts(row, take, pieces):
    """The parts to remember with a chosen take: valid takes of this shot, the last one being the chosen take."""
    if pieces is None:
        return None
    problems = []
    if not isinstance(pieces, list) or not pieces:
        problems.append(dict(path='/pieces', message='must list at least one part'))
    else:
        for index, part in enumerate(pieces):
            version = next((t for t in row['takes'] if isinstance(part, dict) and t['take'] == part.get('take')
                            and t['state'] == 'succeeded' and not t['stale']), None)
            start, end = (part.get('start'), part.get('end')) if isinstance(part, dict) else (None, None)
            if version is None or type(start) not in (int, float) or type(end) not in (int, float) or not 0 <= start < end:
                problems.append(dict(path='/pieces/%d' % index, message='needs a succeeded take of this shot and 0 <= start < end'))
        if not problems and pieces[-1]['take'] != take:
            problems.append(dict(path='/pieces/%d' % (len(pieces) - 1), message='the last part must come from the chosen take'))
    if problems:
        _invalid(problems)
    return [dict(take=p['take'], start=float(p['start']), end=float(p['end'])) for p in pieces]


def choose(state, shot, take, *, by, reason=None, cascade=True, pieces=None, now):
    """Choose a current take, optionally reconnecting descendants automatically.

    `pieces` is [{take, start, end}] to join from several takes of this shot; the last one comes from `take`."""
    _editable(state, by)
    _optional_text(reason, '/reason')
    draft = copied(state)
    row = _shot(draft, shot)
    if row['chosen'] != take:
        _guard(row, by)
    version = _take(row, take)
    if version['state'] != 'succeeded' or version['stale']:
        raise ProductionError('take_not_ready', 'The take is stale or has not succeeded.',
                              details=dict(shot=shot, take=take, state=version['state'], stale=version['stale'],
                                           why='stale' if version['stale'] else 'not_succeeded'))
    kept = _kept_parts(row, take, pieces)
    if row['chosen'] == take:
        if by == 'user' and row['chosen_by'] != 'user':
            row['chosen_by'] = by
            row['pieces'] = kept
            _decision(draft, now, by, 'chosen', shot, take, reason)
            _commit(state, draft, now)
        elif pieces is not None and kept != row.get('pieces'):
            _guard(row, by)
            row['pieces'] = kept
            _decision(draft, now, by, 'chosen', shot, take, reason)
            _commit(state, draft, now)
        return
    row['chosen'], row['chosen_by'] = take, by
    row['pieces'] = kept
    _withdraw_others(row, take)
    _refresh(draft)
    if by != 'user':
        affected = [dict(shot=old['id']) for old, child in zip(state['shots'], draft['shots'])
                    if old['chosen_by'] == 'user' and _chosen(old) and
                    _take(child, old['chosen'])['stale']]
        if affected:
            raise ProductionError('chosen_by_user', 'This change would invalidate a shot chosen by the user.',
                                  details={'shots': affected})
    draft['cancelled'], draft['current_join'] = False, None
    _decision(draft, now, by, 'chosen', shot, take, reason)
    _reconnect_after(draft, row, by, now, cascade)
    _launch_ready(draft, now)
    _commit(state, draft, now)


def reshoot(state, shot, *, by, note=None, changes=None, takes=1, reason=None, now, single_seconds=math.inf):
    """Reserve a fresh generation; keep all previous non-stale takes selectable."""
    _editable(state, by)
    draft = copied(state)
    row = _shot(draft, shot)
    _guard(row, by)
    problems = []
    _count(takes, '/takes', problems)
    if changes is not None and not isinstance(changes, dict):
        problems.append(dict(path='/changes', message='must be an object'))
    elif changes:
        for key in changes:
            if key not in (USER_CHANGES if by == 'user' else CHANGES):
                problems.append(dict(path='/changes/' + str(key), message='is not an allowed shot change'))
        if 'continue' in changes and (changes['continue'] is not False or not (row['continues'] or row.get('opens_from'))):
            problems.append(dict(path='/changes/continue', message='can only be false, on a shot that continues the '
                                 'shot before: it becomes a new shot that starts from the last frame of that shot'))
    _invalid(problems)
    _optional_text(note, '/note')
    _optional_text(reason, '/reason')
    source = draft['screenplay']['shots'][row['index'] - 1]
    changes = dict(changes or {})
    if drama.recording(source) and changes.get('seconds', source.get('seconds')) != source.get('seconds'):
        _invalid([dict(path='/changes/seconds', message='While the audio is set to "Use as is", the duration matches it.')])
    opening = changes.pop('continue', None) is False or bool(row.get('opens_from'))
    if opening and 'seconds' not in changes and 'seconds' not in source:
        # Keep the length the shot had: a continuing shot's default length is not a new shot's.
        changes['seconds'] = drama.shot_seconds(draft['screenplay'], source)
    source.update(deepcopy(changes))
    if source.get('cuts', ()) is None:
        del source['cuts']
    if opening:
        _open_from_previous(draft, row, source)
    # Recheck the complete effective screenplay, transactionally.
    plan(dict(screenplay=draft['screenplay'], takes_per_shot=draft['takes_per_shot'], director=draft['director']),
         fields=False, single_seconds=single_seconds)
    _schedule(draft, row, takes, by, note)
    draft['cancelled'], draft['current_join'] = False, None
    _decision(draft, now, by, 'reshoot', shot, reason=reason)
    _launch_ready(draft, now)
    _commit(state, draft, now)


def _opening_problem(state, row, source):
    """Why this shot cannot become a new shot from the last frame of the shot before, or None (with that take)."""
    previous = _chosen(state['shots'][row['index'] - 2]) if row['index'] > 1 else None
    if previous is None or not previous.get('library_id'):
        return 'needs a chosen, saved take of the shot before', None
    if source.get('references') and not drama.frame_beside_references():
        return ('on a Mac a shot that starts from the last frame of the shot before cannot also carry reference '
                'pictures; this shot has references'), None
    return None, previous


def _open_from_previous(state, row, source):
    """Make a continuing shot a new shot whose first frame is the last frame of the chosen take of the shot before.
    A continuous video holds a limited number of parts; the shots that continue this one count again from here.
    Its earlier takes and its choice stay as they are; they stand while the shot before keeps its take."""
    problem, previous = _opening_problem(state, row, source)
    if problem:
        _invalid([dict(path='/changes/continue', message=problem)])
    source['continue'] = False
    source['first'] = {'library': previous['library_id'], 'frame': 'last'}
    row['continues'] = False
    row['opens_from'] = previous['job']


def _missing(state):
    result = []
    for shot in state['shots']:
        if _chosen(shot):
            continue
        chosen = next((t for t in shot['takes'] if t['take'] == shot['chosen']), None)
        why = 'stale' if chosen and chosen['stale'] else 'not_succeeded' if chosen else shot['state']
        result.append(dict(shot=shot['id'], why=why))
    return result


def _pieces(state, pieces):
    """Validate the parts to join for some shots; returns {shot id: [{job, start, end}]} or None."""
    if not pieces:
        return None
    result, problems = {}, []
    for shot in state['shots']:
        rows = pieces.get(shot['id'])
        if rows is None:
            continue
        found = []
        for row in rows if isinstance(rows, list) else ():
            take = next((t for t in shot['takes'] if t['take'] == row.get('take')
                         and t['state'] == 'succeeded' and not t['stale']), None)
            start, end = row.get('start'), row.get('end')
            if take is None or type(start) not in (int, float) or type(end) not in (int, float) or not 0 <= start < end:
                problems.append(dict(path='/pieces/' + shot['id'], message='needs succeeded takes and 0 <= start < end'))
                break
            found.append(dict(job=take['job'], start=float(start), end=float(end)))
        else:
            if found:
                result[shot['id']] = found
                continue
            problems.append(dict(path='/pieces/' + shot['id'], message='must list at least one part'))
    unknown = sorted(set(pieces) - {s['id'] for s in state['shots']})
    problems += [dict(path='/pieces/' + str(k), message='is not a shot') for k in unknown]
    if problems:
        _invalid(problems)
    return result or None


def _kept_standing(shot):
    rows = shot.get('pieces')
    chosen = shot.get('chosen')
    return bool(rows) and rows[-1]['take'] == chosen and all(
        any(t['take'] == r['take'] and t['state'] == 'succeeded' and not t['stale'] for t in shot['takes']) for r in rows)


def _last_joined(state):
    return next((j for j in reversed(state['joins']) if j['state'] == 'succeeded'), None)


def _filming(state, by=None):
    """Whether a take is being filmed, or waits for it (by: only those this one asked for)."""
    return any(by in (None, take['by']) for shot in state['shots']
               for take in [t for group in shot['pending'] for t in group]
               + [t for t in shot['takes'] if t['state'] in ACTIVE and not t['stale'] and not t['cancel_requested']])


def _selection(state, transition, pieces=None, like=None):
    """(refs, parts) of the takes a join would use now. `like`: an earlier join; a shot whose take is still the one it
    used keeps the parts it was joined from, unless other parts were chosen since."""
    # A crossfade overlaps every neighbouring clip, which would dissolve the cuts inside a shot too.
    # Parts kept with a chosen take stand while their takes do; parts given now replace them for that shot.
    kept = {shot['id']: shot['pieces'] for shot in state['shots'] if _kept_standing(shot)}
    refs = [_chosen(shot)['job'] for shot in state['shots']]
    if transition != 'cut':
        return refs, None
    parts = _pieces(state, {**kept, **(pieces or {})}) or {}
    rechosen = {row['shot'] for row in _since_joined(state) if row['action'] == 'chosen'} if like else ()
    for shot, ref, before in zip(state['shots'], refs, like['takes'] if like else ()):
        if ref == before and not (shot['id'] in rechosen and shot['id'] in parts):
            parts.pop(shot['id'], None)
            if shot['id'] in (like.get('pieces') or {}):
                parts[shot['id']] = deepcopy(like['pieces'][shot['id']])
    return refs, parts or None


def _as_joined(state, last):
    return _selection(state, last['transition'], like=last) == (last['takes'], last.get('pieces'))


def film(state):
    """What can be done with the film as a whole, for the page: {state, version, title, output, error}.

    state: 'first' (every shot has its take and it was never joined), 'again' (its takes are not those it was last joined
    from), 'joining', or None: a shot is missing or being filmed, nothing has changed, the user stopped the film, or it
    is one shot. `version` is the
    number the next join makes, `output` the newest joined video, `error` why the last join did not work."""
    current = next((j for j in state['joins'] if j['ref'] == state['current_join']), None)
    last = _last_joined(state)
    value = dict(state=None, version=len(state['outputs']) + 1, title=state['title'], error=None,
                 output=state['outputs'][-1]['library_id'] if state['outputs'] else None)
    if state['cancelled'] or state.get('paused'):
        return value
    if current and current['state'] in ACTIVE:
        return dict(value, state='joining')
    if len(state['shots']) < 2 or _missing(state) or _filming(state) or last and _as_joined(state, last):
        return value
    # One the user stopped has not failed: it is offered as before.
    return dict(value, state='again' if last else 'first',
                error=deepcopy(current['error']) if current and current['state'] == 'failed' else None)


def join(state, *, by, name=None, now):
    """Join the film as `film` offers it, with the transition it was last joined with. Nothing when it offers no join:
    the same takes are not joined twice."""
    _editable(state, by)
    if name is not None:
        _optional_text(name, '/name')
        if len(name) > MAX_NAME:
            _invalid([dict(path='/name', message='must be at most %d characters' % MAX_NAME)])
    if film(state)['state'] not in ('first', 'again'):
        return
    last = _last_joined(state)
    finish(state, by=by, transition=last['transition'] if last else None, name=name, like=last, now=now)


def later(state, shot, take):
    """How many later shots would have to be filmed again if this take were chosen. One that has a take from before that
    starts from it is connected again instead, and is not counted."""
    row = _shot(state, shot)
    parent, count = _take(row, take)['job'], 0
    for child in state['shots'][row['index']:]:
        if not child['continues'] and not child.get('opens_from'):
            break
        standing = [t for t in child['takes'] if _bound(t) in (None, parent)]
        if child['takes'] and not any(t['state'] == 'succeeded' or t['state'] in ACTIVE + ('paused',) and not t['cancel_requested']
                                      for t in standing):
            count += 1
        # The take of it that would be chosen again (_reconnect), which the next shot starts from.
        remembered = (child.get('choices') or {}).get(parent, {}).get('take')
        kept = next((t for t in standing if t['take'] == child['chosen'] and t['state'] == 'succeeded'), None) \
            or next((t for t in standing if t['take'] == remembered and t['state'] == 'succeeded'), None)
        parent = kept['job'] if kept else False  # False: no take starts from it
    return count


def selectable(state):
    """{shot id: {take: later()}} of the takes that can be chosen and are not."""
    return {shot['id']: {take['take']: later(state, shot['id'], take['take']) for take in shot['takes']
                         if take['state'] == 'succeeded' and not take['stale'] and take['take'] != shot['chosen']}
            for shot in state['shots']}


def finish(state, *, by, transition=None, pieces=None, name=None, like=None, now):
    """Snapshot the chosen refs for a new join, retaining every previous output.

    `pieces` maps a shot id to [{take, start, end}] to join those parts of its takes instead of the chosen take.
    `name` is what the joined video is called; without one it has the film's title. `like`: see _selection."""
    _editable(state, by)
    missing = _missing(state)
    if missing:
        raise ProductionError('not_ready', 'Every shot needs a succeeded, non-stale chosen take.',
                              details={'shots': missing})
    transition = transition if transition is not None else state['screenplay'].get('transition', 'cut')
    if transition not in ('cut', 'crossfade'):
        _invalid([dict(path='/transition', message='must be "cut" or "crossfade"')])
    if by != 'user':
        owned = [shot['id'] for shot in state['shots'] if shot['id'] in (pieces or {}) and shot['chosen_by'] == 'user']
        if owned:
            raise ProductionError('chosen_by_user', 'This shot was chosen by the user.', details={'shots': owned})
    refs, parts = _selection(state, transition, pieces, like)
    current = next((j for j in state['joins'] if j['ref'] == state['current_join']), None)
    if current and current['state'] in ACTIVE and current['takes'] == refs and current['transition'] == transition and current.get('pieces') == parts:
        return
    draft = copied(state)
    ref = '%s:join%d' % (state['id'], len(state['joins']) + 1)
    for shot in draft['shots']:
        if shot['id'] in (pieces or {}):
            shot['pieces'] = None  # The parts given now stand in this join; the ones chosen before do not come back.
    draft['joins'].append(dict(ref=ref, takes=refs, transition=transition, state='waiting', by=by,
                               revision=state['revision'] + 1, library_id=None, seconds=None, error=None,
                               **({'pieces': parts} if parts else {}), **({'name': name} if name else {})))
    draft['current_join'], draft['cancelled'] = ref, False
    _commit(state, draft, now)


def cancel(state, *, by, now):
    """Stop unstarted generations and request cancellation of unfinished takes and joins."""
    _actor(by)
    draft = copied(state)
    found = bool(draft.get('paused'))
    for shot in draft['shots']:
        if shot['pending']:
            found = True
            shot['pending'] = []
        for take in shot['takes']:
            if take['state'] == 'paused':
                take['state'] = 'cancelled'
                take['cancel_requested'] = True
                found = True
            if take['state'] in ACTIVE and not take['cancel_requested']:
                take['cancel_requested'] = True
                found = True
    for join in draft['joins']:
        # The final join stops too; advance cancels it (or tombstones it before it starts).
        if join['state'] in ACTIVE and not join.get('cancel_requested'):
            join['cancel_requested'] = True
            found = True
    if not found:
        raise ProductionError('nothing_to_cancel', 'There are no unfinished takes or joins to cancel.')
    draft['cancelled'] = True
    draft['paused'] = None
    draft['current_join'] = None
    _decision(draft, now, by, 'cancelled')
    _commit(state, draft, now)


def _filmed_since(state):
    """The shots an assistant filmed again after the film was joined, whose new take is done and was neither chosen nor
    passed over since: the film does not show it yet."""
    asked = {}
    for row in _since_joined(state):
        if row['action'] in ('reshoot', 'chosen'):
            asked[row['shot']] = row['action'] == 'reshoot' and row['by'] != 'user'
    found = []
    for shot in state['shots']:
        newest = next((t for t in reversed(shot['takes']) if not t['stale'] and not t['cancel_requested']), None)
        if asked.get(shot['id']) and newest and newest['state'] == 'succeeded' and newest['take'] != shot['chosen']:
            found.append(shot['id'])
    return found


def _todo(state):
    if state.get('paused'):
        return [dict(action='wait', why='The user stopped this film. Wait until the user continues.')]
    if state['status'] in ('finished', 'joining'):
        return [dict(action='choose', shot=shot, why='Its new take is not in the joined film yet. Choose it and finish again to use it.')
                for shot in _filmed_since(state)] if state['status'] == 'finished' else [dict(action='wait', why='The final video is joining.')]
    if all(_chosen(s) for s in state['shots']):
        if left_to_user(state):
            return []
        if _filming(state, 'user'):
            return [dict(action='wait', why='The user is filming another take of a shot.')]
        return [dict(action='finish', why='Every shot has a chosen take.')]
    result = []
    for shot in state['shots']:
        if _chosen(shot):
            continue
        usable = [t for t in shot['takes'] if not t['stale']]
        if any(t['state'] == 'succeeded' for t in usable):
            action, why = 'choose', 'Choose a succeeded, non-stale take.'
        elif shot['state'] == 'failed' and usable and usable[-1].get('halted_by') == 'user':
            action, why = 'wait', 'The user stopped this shot. Reshoot it only when they ask.'
        elif not _usable(shot) and not shot['pending'] and any(t['stale'] for t in shot['takes']):
            action, why = 'reshoot', 'The preceding shot changed; this shot no longer connects.'
        elif (shot['state'] == 'failed' and shot['continues'] and _too_many_parts(shot)
              and _opening_problem(state, shot, state['screenplay']['shots'][shot['index'] - 1])[0] is None):
            result.append(dict(action='reshoot', shot=shot['id'], changes={'continue': False},
                               why='This shot would give the continuous video more parts than one video can have, so '
                                   'the same request fails again. Reshoot it as a new shot that starts from the last '
                                   'frame of the shot before (changes: {"continue": false}).'))
            continue
        elif shot['state'] == 'failed':
            action, why = 'reshoot', 'No selectable take succeeded.'
        else:
            action = 'wait'
            why = 'Waiting for the preceding shot to be chosen.' if shot['state'] == 'waiting' else 'Takes are shooting.'
        result.append(dict(action=action, shot=shot['id'], why=why))
    return result


def _too_many_parts(shot):
    """The shot's latest take failed because its continuous video would have too many parts: refused when the take
    was submitted (the video it continues already has as many parts as it may) or by the backend."""
    latest = next((t for t in reversed(shot['takes']) if not t['stale']), None)
    if not latest or latest['state'] != 'failed':
        return False
    error = latest.get('error') or {}
    if error.get('code') in ('chain_short_parts', 'chain_too_long'):
        return True
    return error.get('code') == 'invalid_request' and any(
        isinstance(row, dict) and row.get('path') == '/continue_from' and str(row.get('allowed', '')).startswith('a video of fewer than')
        for row in error.get('details') or ())


def _public(value):
    """Remove local paths even in free-form notes and screenplay media fields."""
    if isinstance(value, dict):
        return {_public(k): _public(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_public(v) for v in value]
    if isinstance(value, str):
        from ..diagnostics import ABSOLUTE_PATH
        # Keep prose slashes, URLs and bare roots. Once a path starts, use
        # the shared matcher, which includes spaces through the full filename.
        # A file URL (file:///home/..., file://localhost/C:/...) starts one too; the shared matcher reads it whole.
        # A path right after a colon ("error:/home/...") starts one as well, not a URL's "://".
        starts = re.compile(r'''(?<![\w/])(?i:file):(?://[^/\s"'<>]*)?(?:/+|(?=[A-Za-z]:[\\/]))'''
                            r'''|(?<!\w)(?:[A-Za-z]:[\\/](?=[^\s"'<>|])|\\\\[^\\/\s"'<>]+[\\/])'''
                            r'''|(?<![^\W_])(?<!/)(?:(?<!:)|(?=/[^\W\d]))/(?![/\s])[^/"'<>;|\r\n]+/(?![/\s])''')
        parts, cursor = [], 0
        for start in starts.finditer(value):
            if start.start() < cursor:
                continue
            found = ABSOLUTE_PATH.match(value[start.start():])
            if found is None:
                continue
            span = found.group().split(' | ', 1)[0].rstrip()
            parts.extend((value[cursor:start.start()], '[local path]'))
            cursor = start.start() + len(span)
        # Only local paths: this is the user's own assistant and screenplay, not a report that leaves the
        # machine, so an email address or an "Authorization:" line in a character's words stays as written.
        return ''.join(parts) + value[cursor:]
    return value


def view(state):
    """Return the path-free public board; internal job templates stay private."""
    result = {key: copied(state[key]) for key in ('id', 'title', 'revision', 'status', 'director', 'created_at',
                                                   'updated_at', 'screenplay', 'decisions', 'outputs')}
    result['paused'] = deepcopy(state.get('paused'))
    public_states = {'waiting': 'queued', 'cancelling': 'running', 'interrupted': 'failed'}
    current = next((j for j in state['joins'] if j['ref'] == state['current_join']), None)
    result['join'] = (dict(state=public_states.get(current['state'], current['state']),
                           error=deepcopy(current['error'])) if current else None)
    result['shots'] = []
    for shot in state['shots']:
        row = {key: deepcopy(shot[key]) for key in ('id', 'index', 'continues', 'state', 'chosen', 'chosen_by')}
        row['pieces'] = deepcopy(shot.get('pieces'))
        if shot.get('opens_from'):
            row['opens_from'] = shot['opens_from']
        # The cast of the latest submitted take: cards are read when a take is submitted.
        latest = next((t for t in reversed(shot['takes']) if 'cast_reference' in t), {})
        row.update(cast_reference=latest.get('cast_reference'), cast_omitted=deepcopy(latest.get('cast_omitted', [])),
                   cast_voice_omitted=deepcopy(latest.get('cast_voice_omitted', [])),
                   cast_missing=deepcopy(latest.get('cast_missing', [])),
                   cast_pictures_each=latest.get('cast_pictures_each'))
        row['takes'] = []
        for take in shot['takes']:
            item = {key: deepcopy(take[key]) for key in ('take', 'job', 'generation', 'seed', 'state', 'stale',
                                                        'continues_take', 'note', 'by', 'library_id', 'seconds')}
            item['state'] = public_states.get(item['state'], item['state'])
            if take.get('opens_take'):
                item['opens_take'] = take['opens_take']
            item['cast'] = deepcopy(take.get('cast'))
            row['takes'].append(item)
        result['shots'].append(row)
    result['todo'] = _todo(state)
    return _public(result)
