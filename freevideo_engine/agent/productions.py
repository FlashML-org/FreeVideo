"""Durable execution of the pure production machine, sharing Jobs' queue and lock.

State, operation replies, rejected submissions and cancellation tombstones share
one atomic receipt. Persist intent before dispatch; Jobs persists parent.ref in
its own submission transaction, so a crash between the two writes cannot repeat
an accepted child. No director loop or model calls are started here.
"""
import asyncio
from copy import deepcopy
from datetime import datetime
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
from statistics import median
import tempfile
import threading
import time
import uuid

from . import drama, production, schema, spec, errors, operation_receipts, take_qa
from .jobs import DONE, JobError, chain_after, chain_limit, iso, parts_problems
from .forecast import generation_estimate
from .length import WAIT_SECONDS, capability_table, single_frame_limit
from .. import chain_plan, shared_file

SHEET_LEAST, SHEET_MOST = 6, 24  # frames per take when the caller gives no count: one per second

MAX_GENERATION = 4  # Generations are zero-based: original 0, reshoots 1 through 4.
MAX_CHILDREN = 60   # Includes assembly, rejected submissions and resumed attempts.
# The longest a film's start (or a reshoot's changes) waits for the English of its prompt texts (prompt_english), and
# the whole call at most: well under an agent client's 60 s answer time. Less than ENGLISH_LEAST left: asked behind.
ENGLISH_WAIT = 40
CALL_SECONDS = 50
ENGLISH_LEAST = 10
MAX_WAITERS = 32    # Long GET waits served at once; more callers receive the current state.
MAX_WAIT = 25
QUIET_SECONDS = 30  # A film with every take chosen and nothing done to it for this long: nobody else is about to join it.
READY_SECONDS = 20.  # A long shot that needs the first table after a start waits this long more, then is asked to retry.
REQUEST_ID = re.compile(r'r-[0-9a-f]{32}')
_NAME = re.compile(r'[A-Za-z0-9_-]{1,64}')
_POINTER = re.compile(r'(?:/(?:[A-Za-z0-9_-]{1,64}|\?))*|/')
_GOT = re.compile(r'missing|None|True|False|-?\d{1,20}(?:\.\d{1,20})?(?:e[+-]?\d{1,3})?|<string length \d{1,9}>|<[A-Za-z_]{1,32}>')
_ROW_KEYS = frozenset(('path', 'field', 'allowed', 'got', 'message', 'next'))


def _seconds(stamp):
    """An iso() time as seconds since the epoch."""
    return datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp()


def _film_name(state, ref, name=None):
    """What a joined film is called: the name it was asked for with, else the film's title, numbered from the second."""
    title = ' '.join((state.get('title') or '').split())
    if name or not title:
        return name
    number = sum(join['state'] == 'succeeded' for join in state['joins'] if join['ref'] != ref) + 1
    tail = ' · %d' % number if number > 1 else ''
    return title[:production.MAX_NAME - len(tail)] + tail


def _quoted(title):
    return '"%s"' % title if title else 'the film'


def _beats(play):
    """The outline the user reads, and is asked about when that is turned on: what happens in each beat, one line each; none without an outline."""
    outline = play.get('outline') if isinstance(play.get('outline'), dict) else {}
    return [' '.join(beat['what'].split()) for beat in outline.get('beats') or []] or None


def _detail(value):
    """Domain details carry identifiers only; anything else is not repeated."""
    if value is None or type(value) in (bool, int):
        return value
    return value if isinstance(value, str) and _NAME.fullmatch(value) else '?'


def _rows(error):
    """Shared diagnostics for a domain error: validator-made rows stay, other problems are rebuilt."""
    if not error.problems:
        return [{k: _detail(v) for k, v in error.details.items()}] if error.details else []
    rows = []
    for row in error.problems:
        if row.get('_safe'):
            rows.append({k: deepcopy(v) for k, v in row.items() if k != '_safe'})
        else:
            # Character names are caller-chosen keys: a pointer may name the place, never the key.
            path = re.sub(r'(?<=/characters/)[^/]*', '?', row['path']) if isinstance(row.get('path'), str) else row.get('path')
            rows.append({k: v for k, v in schema.problem_diagnostic(
                path, production._public(row.get('message'))).items() if k != '_safe'})
    return rows


def pictures_each(resolved):
    """Pictures per person a shot used; None when no card was carried."""
    return resolved['pictures_each'] if resolved['people'] else None


class MaterialRejected(JobError):
    """External callers named material the content-only boundary does not admit: the job validation error."""
    status = 422

    def __init__(self, rows):
        super().__init__('invalid_request', 'The material is not accepted here.')
        self.rows = rows

    def view(self):
        return errors.validation(self.rows)


# A paused film keeps its own wording; the shared code's text speaks of work sessions.
FILM_STOPPED_NEXT = 'Wait for the user to continue the film; do not retry or start a new one.'


class ProductionFailure(JobError):
    def __init__(self, error):
        super().__init__(error.code, error.message)
        self.status = errors.PRODUCTION_STATUS.get(error.code, errors.ERRORS[error.code][0])
        message = production._public(error.message) if isinstance(error.message, str) else ''
        rows = _rows(error)
        if error.code == 'invalid_screenplay' and rows and all('field' in row for row in rows):
            # Like a request validation error: every problem with its field, as the tool text shows only this.
            message = '; '.join(row['message'] for row in rows)[:2000]
        self.error = errors.build(error.code, validation=True, message=message[:2000],
            details=rows, next_action=(FILM_STOPPED_NEXT if error.code == 'stopped_by_user' else error.next))
        if error.code == 'not_ready':
            self.error['retryable'] = False

    def view(self):
        return deepcopy(self.error)


def _domain(operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except production.ProductionError as error:
        raise ProductionFailure(error) from None


def _safe_row(row):
    """The row unchanged when it is exactly what schema.diagnostic would have produced, else None."""
    if not isinstance(row, dict) or set(row) != _ROW_KEYS or not all(isinstance(row[k], str) for k in _ROW_KEYS):
        return None
    path, allowed, got = row['path'], row['allowed'], row['got']
    if (row['field'] != path or not _POINTER.fullmatch(path) or not _GOT.fullmatch(got)
            or not 0 < len(allowed) <= 200 or any(c in allowed for c in '/\\\n\r')):
        return None
    if row['message'] != '%s must be %s; received %s.' % (path, allowed, got):
        return None
    if row['next'] != 'Set %s to %s.' % (path, allowed) and not (
            row['next'].startswith('Use %s ' % path) and row['next'].endswith('.') and len(row['next']) <= 300
            and not any(c in row['next'][len(path):] for c in '\\\n\r')):
        return None
    return dict(row)


def _safe_error(error):
    """Use the job boundary, never production._public's best-effort path regex.

    Rebuilding legacy/backend errors removes arbitrary strings (including paths
    with spaces). Only the service's own request id format and exact schema
    diagnostics survive; everything else is rebuilt from the code table.
    """
    if not isinstance(error, dict) or not error:
        return None
    code = error.get('code') if isinstance(error.get('code'), str) else None
    request = error.get('request_id')
    request = request if isinstance(request, str) and REQUEST_ID.fullmatch(request) else errors.request_id()
    details = error.get('details')
    result = errors.build(code, details=details, request=request, action_required=code != 'cancelled')
    rows = [_safe_row(row) for row in details] if isinstance(details, list) and details else []
    if rows and all(rows):
        result.update(details=rows, message='; '.join(row['message'] for row in rows))
    return dict(result, **errors.reasons(error))


def failure(view):
    """The current failure, excluding old takes superseded by a usable take."""
    if view.get('stalled'):
        return view['stalled'], None
    join = view.get('join') or {}
    if join.get('state') in ('failed', 'interrupted') and join.get('error'):
        return join['error'], join.get('task')
    for shot in view.get('shots', []):
        if shot['state'] == 'failed':
            take = next((t for t in reversed(shot['takes']) if t.get('error') and not t['stale']), {})
            if take:
                return take['error'], take.get('task')
    if view.get('director_stopped'):
        return dict(code='director_stopped', message=errors.ERRORS['director_stopped'][2]), None
    return None, None


class Productions:
    def __init__(self, jobs):
        self.jobs = jobs
        self.directory = jobs.directory / 'productions'
        self.records = {}
        self.changed = threading.Condition(jobs.lock)
        self._waiters = {}
        self._waiter_lock = threading.Lock()
        # gate(action, *, by, estimate_seconds, refs, question, shape, beats) raises when the user must approve first.
        self.gate = None
        # story(session, text): a film the agent started without being asked about: its outline, for the chat.
        self.story = None
        # transcribe(path) -> heard text; a machine without a speech model gets a note instead of a comparison.
        self.transcribe = take_qa.recognise
        self._inspecting = set()
        # note(session, event) writes what the built-in director did into the film's conversation.
        self.note = None
        # The built-in director of each film runs on its own thread: {id: (thread, revision it stopped at or None)}.
        self._directors = {}
        self._closed = threading.Event()
        self.load()
        jobs.parent_allowed = self.allows

    def load(self):
        shared_file.retry_set_aside(self.directory)
        try:
            paths = sorted(self.directory.glob('*.json'))
        except OSError:
            logging.getLogger(__name__).warning('Could not list saved films; starting without them')
            return
        for path in paths:
            try:
                record = json.loads(shared_file.read_text(path))
                state = record['state']
                schema.validate(schema.PRODUCTION, state['id'])
                if path.stem != state['id'] or state['version'] != 1 or type(state['revision']) is not int:
                    raise ValueError('Invalid receipt identity')
                if not isinstance(record['children'], dict):
                    raise ValueError('Invalid execution receipts')
                record['receipts'] = operation_receipts.load(record['receipts'])
                json.dumps(record, allow_nan=False)
                request = dict(screenplay=state['screenplay'],
                    takes_per_shot=state['takes_per_shot'], director=state['director'])
                for ref, child in record['children'].items():
                    schema.validate(schema.REF, ref)
                    if child['status'] not in DONE:
                        raise ValueError('Invalid child receipt')
                if not isinstance(record.get('submitting', []), list):
                    raise ValueError('Invalid submission marker')
                # Films finished before projects were made keep only their MP4: an update opens no old film.
                if 'projects' not in record and state['outputs']:
                    record['projects'] = {o['job']: dict(id=None, done=True) for o in state['outputs']}
                if not isinstance(record.get('projects', {}), dict):
                    raise ValueError('Invalid project links')
                production.view(state)
                try:
                    checked = production.plan(request, fields=False, single_seconds=math.inf)  # saved: the limit held when it was accepted
                    if [s['id'] for s in state['shots']] != [s['id'] for s in checked['preview']['shots']]:
                        raise JobError('internal_error', 'Saved shots differ from the current plan')
                    production.advance(deepcopy(state), deepcopy(record['children']), now=state['updated_at'])
                except (production.ProductionError, JobError) as error:
                    # A readable record that cannot advance yet is kept, never renamed away.
                    record['stalled'] = self._stalled(error)
                    logging.getLogger(__name__).warning('Kept a readable production receipt stalled (%s)',
                                                        record['stalled']['code'])
                self.records[state['id']] = record
            except OSError:
                # The system did not let it be read this time: nothing is known to be wrong with it, so it stays.
                logging.getLogger(__name__).warning('A production receipt could not be read; it is kept, and other films remain available')
            except (ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError):
                try:
                    path.replace(path.with_name(path.name + '.bad-' + uuid.uuid4().hex))
                except OSError:
                    # A receipt that cannot be moved aside is left in place; the agent still starts.
                    logging.getLogger(__name__).warning('Skipped an invalid production receipt that could not be renamed')
                else:
                    logging.getLogger(__name__).warning('Isolated an invalid production receipt; other films remain available')

    def _stalled(self, error):
        code = error.code if isinstance(getattr(error, 'code', None), str) and error.code in errors.ERRORS else 'internal_error'
        return errors.with_reason(dict(code=code, message=errors.ERRORS[code][2], at=iso(self.jobs.clock())))

    def _save(self, record):
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / (record['state']['id'] + '.json')
        temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
        try:
            with temporary.open('x', encoding='utf-8') as stream:
                json.dump(record, stream, ensure_ascii=False, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            from .. import private_store
            from ..private_refs import uses
            with private_store.LOCK:
                shared_file.replace(temporary, path)
                private_store.claim(uses(json.dumps(record, ensure_ascii=False)))
        finally:
            temporary.unlink(missing_ok=True)
        self.records[record['state']['id']] = record
        self.changed.notify_all()
        self._wake(record['state']['id'])

    def _wake(self, identity):
        """Tell asynchronous long-waiters on the event loop that a revision may have changed."""
        with self._waiter_lock:
            slots = list(self._waiters.get(identity, ()))
        for loop, event in slots:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:  # that loop has already closed
                pass

    def _record(self, identity):
        if identity not in self.records:
            raise JobError('not_found', 'The film does not exist')
        return self.records[identity]

    def _receipt(self, scope, payload, ref, client=None):
        if ref is None:
            return None, None
        schema.validate(schema.REF, ref)
        digest = hashlib.sha256(json.dumps(dict(scope=scope, body=payload), sort_keys=True,
            separators=(',', ':'), allow_nan=False).encode()).hexdigest()
        for record in self.records.values():
            for old in record['receipts']:
                if old['key'] != ref or old.get('client') != client:
                    continue
                if old['digest'] != digest:
                    raise JobError('idempotency_conflict', 'Key already used')
                return digest, deepcopy(old['result'])
        return digest, None

    def _jobs(self, identity):
        return {row['parent']['ref']: row for row in self.jobs.rows()
                if row.get('parent', {}).get('production') == identity}

    def _children(self, record):
        children = deepcopy(record['children'])
        for ref, row in self._jobs(record['state']['id']).items():
            # Authoritative jobs override tombstones: a success may win a cancel race.
            children[ref] = dict(status=row['status'], result=deepcopy(row.get('result')),
                                 error=_safe_error(row.get('error')),
                                 **({'by': 'user'} if row.get('cancelled_by') == 'user' else {}))
        return children

    def _count(self, record):
        state = record['state']
        refs = set(record['children']) | set(self._jobs(state['id']))
        unreserved = 0
        for shot in state['shots']:
            for take in shot['takes'] + [t for group in shot['pending'] for t in group]:
                if take['job']:
                    refs.add(take['job'])
                else:
                    unreserved += 1
                refs.update(row['job'] for row in take.get('stopped', []))
        refs.update(row['ref'] for row in state['joins'])
        return len(refs) + unreserved

    def allows(self, parent):
        """May Jobs still run the child that carries this parent? Registered as Jobs.parent_allowed."""
        try:
            identity, ref = parent['production'], parent['ref']
        except (KeyError, TypeError):
            return False
        with self.changed:
            record = self.records.get(identity)
            if record is None or ref in record['children']:
                return False
            state = record['state']
            if state['cancelled'] or state['status'] == 'cancelled':
                return False
            for shot in state['shots']:
                for take in shot['takes']:
                    if take['job'] == ref:
                        # A joined film needs no more takes, but one the user asked for is filmed all the same.
                        return (take['state'] in production.ACTIVE and not take['cancel_requested']
                                and (state['status'] != 'finished' or take['by'] == 'user')
                                and not state.get('paused'))
            # A running join is not suspended by pause; only a current join may start.
            return any(join['ref'] == ref and join['state'] in production.ACTIVE for join in state['joins'])

    def _material(self, state, *, local=True):
        """The submission material policy applied to the planned shots before anything runs.

        In-process callers may name local files; external HTTP callers may not."""
        problems, placeholder = [], 'j000000000000'
        for shot in state['shots']:
            takes = shot['takes'] + [t for group in shot['pending'] for t in group]
            if not takes:
                continue
            item = deepcopy(takes[0]['spec'])
            item.pop('ref', None)
            continued = bool(item.get('continue_from'))
            if continued:
                item['continue_from'] = dict(from_job=placeholder)
            prefix = '/screenplay/shots/%d' % (shot['index'] - 1)
            try:
                normalized = spec.check(item, local=local)
            except spec.SpecError as error:
                for row in error.errors:
                    if not row.get('_safe'):
                        problems.append(schema.problem_diagnostic(prefix, 'has unsupported material'))
                        continue
                    old, new = row['path'], prefix + row['path']
                    problems.append(dict(row, path=new, field=prefix + row.get('field', old),
                        message=row['message'].replace(old, new, 1), next=row['next'].replace(old, new, 1)))
                continue
            if continued or shot['continues']:
                # The same length rule as at submission, with this computer's single-run limit rather than the
                # 15 s default: a shot that cannot be cut into parts of at least 5 s is refused here instead of
                # starting a film in which that shot never gets a job. A shot not yet submitted carries no parent.
                try:
                    pinned = spec.normalize(dict(item, continue_from=dict(from_job=placeholder)), port=self.jobs.port)
                except spec.SpecError:
                    pinned = None  # Its other problems are reported where they are found.
                if pinned is not None:
                    problems.extend(parts_problems(pinned, None, prefix))
            for dependency in normalized['depends_on']:
                if not (continued and dependency == placeholder) and dependency not in self.jobs.jobs:
                    problems.append(schema.diagnostic(prefix + '/first', 'a job that exists on this server', dependency))
        if problems and not local:
            raise MaterialRejected(problems)
        if problems:
            _domain(production._invalid, problems)

    def _chain_parts(self, state):
        """Refuse a screenplay with a run of continuing shots longer than one video can be (_chain_problems)."""
        problems = self._chain_problems(state)
        if problems:
            _domain(production._invalid, problems)

    def _chain_problems(self, state):
        """Shots that continue one another make one video, which the backend holds to a number of parts when each
        take is made. Count the parts of every run of continuing shots as planned, with the same limit, so a run
        that goes past it is refused before the shots before it are made.

        Each shot is counted at its latest take or planned generation; the backend counts the take that is chosen,
        which can be shorter. Counting the latest one refuses no run that the latest lengths would let finish."""
        runner = getattr(self.jobs.port, 'chain_runner', lambda: None)()
        problems, earlier, first = [], (0, False), None
        for shot in state['shots']:
            takes = shot['takes'] + [t for group in shot['pending'] for t in group]
            item = deepcopy(takes[-1]['spec']) if takes else None
            if item is None:
                earlier, first = (0, False), None
                continue
            item.pop('ref', None)
            if shot['continues']:
                item['continue_from'] = dict(from_job='j000000000000')
            else:
                item.pop('continue_from', None)
            try:
                pinned = spec.normalize(item, port=self.jobs.port)
                parts, short = chain_after(pinned, runner, earlier)
                limit = chain_limit(pinned, runner, short)
            except (spec.SpecError, ValueError, KeyError, TypeError):
                earlier, first = (0, False), None  # its length is reported by its own checks
                continue
            if not shot['continues'] or first is None:
                first = shot
            if parts > limit:
                path = '/screenplay/shots/%d/continue' % (shot['index'] - 1)
                widest = chain_limit(pinned, runner, False)
                why = (' when a continuing part is shorter than %d seconds' % chain_plan.FULL_PART_SECONDS
                       if limit < widest else '')
                other = ('make every continuing shot of this run at least %d seconds long' % chain_plan.FULL_PART_SECONDS
                         if limit < widest else 'make the shots of this run fewer or shorter')
                problems.append(dict(
                    path=path, field=path, got='True', _safe=True,
                    allowed='a new shot (no continue): the video from shot %d would have %d parts' % (first['index'], parts),
                    message=('With shot %d, the continuous video that starts at shot %d would have %d parts; one video can '
                             'have up to %d parts%s.' % (shot['index'], first['index'], parts, limit, why)),
                    next='Make shot %d a new shot (set continue to false), or %s.' % (shot['index'], other)))
                # Count on as if this shot were cut, so each run is reported once.
                alone = {k: v for k, v in pinned.items() if k != 'continue_from'}
                earlier, first = chain_after(alone, runner), shot
                continue
            earlier = (parts, short)
        return problems

    def _recorded(self, request, *, local=True):
        """The request with every shot that uses a recording as it is as long as the selected part of that recording.

        Read before anything else looks at the lengths, so cuts, limits, estimates and the board all go by it. A part
        that ends after the file does, is too short, or cannot be read is refused here: never cut without a word."""
        play = request.get('screenplay') if isinstance(request, dict) else None
        shots = play.get('shots') if isinstance(play, dict) else None
        found = [(i, *drama.recording(shot)) for i, shot in enumerate(shots if isinstance(shots, list) else [])
                 if isinstance(shot, dict) and not shot.get('continue') and drama.recording(shot)]
        if not found:
            return request
        from ..original_audio import AudioUseError, inspect
        request, problems = deepcopy(request), []
        for i, j, ref in found:
            path = '/screenplay/shots/%d/references/%d' % (i, j)
            try:
                item = spec.media_item(ref, path, early=True)
            except spec.SpecError:
                continue  # The screenplay's own check reports it.
            if 'path' in item and not local:
                continue  # Refused with the other local files (_material); never read for an outside caller.
            try:
                file = self.jobs.port.input_path(item['file']) if 'file' in item else Path(item['path']).expanduser()
                if not file.is_file():
                    problems.append(dict(path=path, message='must be a file that is there: upload the recording first'))
                    continue
                info = inspect(dict(kind='audio', path=str(file), use='original',
                                    **({'range': item['range']} if 'range' in item else {})), max_seconds=chain_plan.MAX_SECONDS)
            except AudioUseError as error:
                problems.append(dict(path=path, message='must be a recording that can be used as it is: ' + error.message_en))
            except (JobError, ValueError, OSError):
                problems.append(dict(path=path, message='must be a recording that can be read'))
            else:
                request['screenplay']['shots'][i]['seconds'] = (info['end_sample'] - info['start_sample']) / info['sample_rate']
        _domain(production._invalid, problems)
        return request

    def _single_seconds(self, request):
        """The longest shot this machine generates at once for the film's size and quality; unknown keeps 15 s."""
        play = request.get('screenplay') if isinstance(request, dict) else None
        try:
            probe = dict(prompt='x', aspect=play.get('aspect', '9:16'), quality=play.get('quality', 'light'), seconds=15)
            if play.get('megapixels'):
                probe['megapixels'] = play['megapixels']
            probe = spec.normalize(probe, port=self.jobs.port)
            # Pictures and cards make the shot a reference generation, which has its own limit.
            table = capability_table(self.jobs.port, probe, wait=WAIT_SECONDS, task='ref2va')
            waiting = table.get('status') == 'computing' and drama.needs_machine_limit(play)
            if waiting:
                table = capability_table(self.jobs.port, probe, wait=READY_SECONDS, task='ref2va')
                waiting = table.get('status') == 'computing'
            if not waiting:
                return chain_plan.single_seconds(single_frame_limit(probe, table=table))
        except Exception:  # A film that does not normalize is reported by its own checks.
            return chain_plan.BLOCK_SECONDS
        # A limit not worked out yet is not a low limit: the same request can succeed in a moment.
        raise JobError('capabilities_computing', 'Capabilities are being worked out',
                       retry_after_seconds=table.get('retry_after_seconds'))

    def _reshoot_seconds(self, identity, shot, changes):
        """The limit for a shot that changes; a reshoot with no changes keeps what was accepted. Call without the lock."""
        if not changes or not isinstance(changes, dict):
            return math.inf
        with self.changed:
            state = deepcopy(self._record(identity)['state'])
        try:
            state['screenplay']['shots'][production._shot(state, shot)['index'] - 1].update(changes)
        except production.ProductionError:  # production.reshoot reports it.
            return math.inf
        return self._single_seconds(dict(screenplay=state['screenplay']))

    def shot_range(self, identity, shot, changes):
        """(shortest, longest) whole seconds a shot can be with these changes."""
        single_seconds = self._reshoot_seconds(identity, shot, changes)
        with self.changed:
            state = deepcopy(self._record(identity)['state'])
        source = state['screenplay']['shots'][_domain(production._shot, state, shot)['index'] - 1]
        # As a new shot it starts from a picture (production._open_from_previous).
        source.update(changes, **({'first': True} if (changes or {}).get('continue') is False else {}))
        return drama.seconds_range(state['screenplay'], source, single_seconds)

    def plan(self, request, *, local=True):
        request = self._recorded(request, local=local)
        single_seconds = self._single_seconds(request)
        result = _domain(production.plan, {k: v for k, v in request.items() if k != 'ref'},
                         single_seconds=single_seconds)
        state = _domain(production.new, 'dplanpreview', result['request'], now=iso(self.jobs.clock()),
                        single_seconds=single_seconds)
        play = result['request']['screenplay']
        with self.changed:
            cards = self._cards(play)
        self._material(state, local=local)
        self._chain_parts(state)
        problems = []
        for i, (row, source, shot) in enumerate(zip(result['preview']['shots'], play['shots'], state['shots'])):
            # The same resolution a take gets when it is submitted, with the cards as they are now.
            first = next((t for s, t in self._takes(state) if s is shot), None)
            resolved = self._carry(play, source, cards, first and first['spec'], continues=shot['continues'])
            row['prompt'] = drama.with_cast(row['prompt'], resolved)
            row.update(cast_reference=resolved['cast_reference'], cast=resolved['people'],
                       cast_omitted=resolved['omitted'], cast_voice_omitted=resolved['voice_omitted'],
                       cast_voice_shared=resolved['voice_shared'], cast_missing=resolved['missing'],
                       cast_pictures_each=pictures_each(resolved),
                       references=len(resolved['references']) + resolved['own_pictures'])
            try:
                spec._text(row['prompt'], '/screenplay/shots/%d/prompt' % i)
            except spec.SpecError as error:
                problems.extend(error.errors)
        _domain(production._invalid, problems)
        preview = dict(state=state, estimates={})
        with self.changed:
            self._prepare_estimates(preview)
            result['estimate'] = dict(seconds=self._progress(preview)['estimate_seconds'])
        return result

    @staticmethod
    def _takes(state):
        for shot in state['shots']:
            for take in shot['takes'] + [t for group in shot['pending'] for t in group]:
                yield shot, take

    def _take_estimate(self, state, shot, take, item=None):
        """Forecast a submission intent, or its final resolved material at dispatch."""
        try:
            item = deepcopy(take['spec'] if item is None else item)
            if shot['continues']:
                item['continue_from'] = dict(from_job='j000000000000')
            if item.get('continue_from', {}).get('ref'):
                item['continue_from'] = dict(from_job='j000000000000')
            resolved = self._carry(state['screenplay'], state['screenplay']['shots'][shot['index'] - 1],
                                   self._current(state['screenplay']), item, continues=shot['continues'])
            if resolved['references']:
                item['media'] = dict(references=self._own(item) + deepcopy(resolved['references']))
            estimate, revision = generation_estimate(self.jobs.port, spec.normalize(item, port=self.jobs.port))
            return dict(estimate, revision=revision)
        except Exception:  # Timing is optional; a forecast failure must not reject a film or job.
            return dict(seconds=None, basis=None, reason='unavailable')

    def _shape(self, state, only=None):
        """Size and length of what a confirmation asks to make: the first shot's canvas, every shot's seconds added up."""
        try:
            rows = []
            for shot in state['shots']:
                take = next((t for s, t in self._takes(state) if s is shot and not t['stale'] and t['state'] != 'cancelled'), None)
                if take is None or only not in (None, shot['id']):
                    continue
                item = deepcopy(take['spec'])
                if shot['continues']:
                    item['continue_from'] = dict(from_job='j000000000000')
                rows.append(spec.normalize(item, port=self.jobs.port))
            if not rows:
                return {}
            return dict(width=rows[0]['width'], height=rows[0]['height'], seconds=round(sum(row['seconds'] for row in rows), 3))
        except Exception:  # The card is complete without it; a failure here must not reject a film.
            return {}

    def _join_estimate(self, state, previous=None):
        """Use only successful local joins with the same input geometry and transition."""
        shapes = []
        for shot in state['shots']:
            take = production._chosen(shot) or next((t for s, t in self._takes(state)
                if s is shot and not t['stale'] and t['state'] != 'cancelled' and not t['cancel_requested']), None)
            if take is None:
                return dict(seconds=None, basis=None, reason='no_matching_estimate')
            item = deepcopy(take['spec'])
            item.pop('continue_from', None)
            normalized = spec.normalize(item, port=self.jobs.port)
            shapes.append([normalized[k] for k in ('width', 'height', 'frames')])
        current = next((j for j in state['joins'] if j['ref'] == state['current_join']), None)
        transition = current['transition'] if current else state['screenplay'].get('transition', 'cut')
        seconds = state['screenplay'].get('transition_seconds', .5)
        signature = dict(shapes=shapes, transition=transition, transition_seconds=seconds)
        if previous and previous.get('signature') == signature and previous.get('ref') == state['current_join']:
            return previous
        samples = []
        for row in self.jobs.rows():
            if row['kind'] != 'assemble' or row['status'] != 'succeeded':
                continue
            saved = row['spec']
            if saved.get('transition', 'cut') != transition or saved.get('width') or saved.get('height'):
                continue
            if saved.get('audio', True) is not True or (
                    transition == 'crossfade' and saved.get('transition_seconds', .5) != seconds):
                continue
            if any(set(clip) != {'from_job'} for clip in saved['clips']):
                continue
            inputs = [self.jobs.jobs.get(c.get('from_job'), {}).get('spec', {}) for c in saved['clips']]
            if [[s.get(k) for k in ('width', 'height', 'frames')] for s in inputs] != shapes:
                continue
            start, end = row.get('started_at'), row.get('finished_at')
            if (type(start) in (int, float) and type(end) in (int, float)
                    and math.isfinite(end - start) and end > start):
                samples.append(end - start)
        return dict(signature=signature, ref=state['current_join'], seconds=median(samples) if samples else None,
                    basis='matching_local_joins' if samples else None,
                    **({} if samples else {'reason': 'no_matching_estimate'}))

    def _prepare_estimates(self, record):
        """Save planned takes before replying; final material is frozen before Jobs.submit."""
        estimates = record.setdefault('estimates', {})
        for shot, take in self._takes(record['state']):
            if take['job'] and take['job'] not in estimates:
                estimates[take['job']] = self._take_estimate(record['state'], shot, take)
        # A choice or changed screenplay can change the inputs to the final join.
        previous = record.get('join_estimate', {})
        try:
            record['join_estimate'] = self._join_estimate(record['state'], previous)
        except Exception:  # Optional forecasts cannot make an otherwise valid operation fail.
            record['join_estimate'] = dict(seconds=None, basis=None, reason='unavailable')

    def _elapsed(self, state):
        def stamp(value):
            return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
        ended = next((d['at'] for d in reversed(state['decisions'])
                      if d['action'] == state['status']), state['updated_at'])
        end = stamp(ended) if state['status'] in ('finished', 'cancelled') else self.jobs.clock()
        paused, stopped = None, 0.
        for decision in state['decisions']:
            if decision['action'] not in ('paused', 'resumed', 'cancelled'):
                continue
            at = min(end, stamp(decision['at']))
            if decision['action'] == 'paused' and paused is None:
                paused = at
            elif decision['action'] in ('resumed', 'cancelled') and paused is not None:
                stopped += max(0., at - paused)
                paused = None
        if paused is not None:
            stopped += max(0., end - paused)
        return round(max(0., end - stamp(state['created_at']) - stopped), 3)

    def _progress(self, record):
        state = record['state']
        children = self._jobs(state['id'])
        completed, running, fractions, estimates = 0, [], [], []
        def fraction(row, status):
            if status in ('succeeded', 'failed', 'interrupted'):
                return 1.
            value = (self.jobs.progress(row) or {}).get('fraction') if row and status == 'running' else None
            return min(1., max(0., value)) if type(value) in (int, float) and math.isfinite(value) else 0.
        waiting = set()  # built-in shots whose first live take is still going: the others are withdrawn once it is chosen
        for shot, take in self._takes(state):
            child = children.get(take['job'])
            status = child['status'] if child and take['state'] != 'paused' else take['state']
            if take['stale'] or status == 'cancelled' or (take['cancel_requested'] and status != 'succeeded'):
                continue
            if state['director'] == 'builtin':
                if shot['id'] in waiting:
                    continue
                if status not in ('succeeded', 'failed', 'interrupted'):
                    waiting.add(shot['id'])
            part = fraction(child, status)
            completed += status in ('succeeded', 'failed', 'interrupted')
            fractions.append(part)
            estimates.append(record.get('estimates', {}).get(take['job'], {}).get('seconds'))
            if status == 'running':
                running.append(dict(shot=shot['id'], take=take['take'], fraction=part))
        current = next((j for j in state['joins'] if j['ref'] == state['current_join']), None)
        child = children.get(state['current_join'])
        joined = bool(current and (child['status'] if child else current['state']) == 'succeeded')
        join_fraction = fraction(child, child['status'] if child else current['state']) if current else 0.
        fractions.append(join_fraction)
        estimates.append(record.get('join_estimate', {}).get('seconds'))
        known = all(type(e) in (int, float) and math.isfinite(e) and e > 0 for e in estimates)
        total = sum(estimates) if known else None
        overall = sum(e * f for e, f in zip(estimates, fractions)) / total if known else sum(fractions) / len(fractions)
        remaining = sum(e * (1. - f) for e, f in zip(estimates, fractions)) if known else None
        if state['status'] == 'finished':
            overall, remaining = 1., 0. if known else None
        return dict(takes=dict(completed=completed, total=len(fractions) - 1),
                    shots=dict(completed=sum(production._chosen(s) is not None for s in state['shots']),
                               total=len(state['shots'])), running=running,
                    join=dict(completed=joined, fraction=join_fraction), fraction=overall,
                    elapsed_seconds=self._elapsed(state), estimate_seconds=total, remaining_seconds=remaining)

    @staticmethod
    def _elapsed_budget(progress):
        if progress['estimate_seconds'] is not None and progress['elapsed_seconds'] > 1.5 * progress['estimate_seconds']:
            return dict(reason='elapsed', elapsed_seconds=progress['elapsed_seconds'],
                        estimate_seconds=progress['estimate_seconds'])
        return None

    def _cards(self, play):
        """The current cards of a new film; every characters.<key>.card must be in the library. Hold the lock."""
        cards = self._current(play)
        rows = [schema.diagnostic('/screenplay/characters/?/card', 'a card ID listed by GET /freevideo/agent/v1/cast',
                                  identity) for identity, card in sorted(cards.items()) if card is None]
        if rows:
            raise ProductionFailure(production.ProductionError('invalid_screenplay',
                'A character names a card that is not in the cast library.', problems=rows, details={'problems': rows}))
        return cards

    def _preflight(self, before, draft):
        """Run the next advance on a copy: a failure, or a new generation over the limit, rejects the whole operation."""
        preview = deepcopy(draft)
        _domain(production.advance, preview['state'], self._children(preview), now=iso(self.jobs.clock()))
        for old, new in zip(before['state']['shots'] if before else [], preview['state']['shots']):
            if self._generations(new) > MAX_GENERATION and self._generations(new) > self._generations(old):
                raise JobError('reshoot_limit', 'Too many generations')
        if self._count(preview) > max(MAX_CHILDREN, self._count(before) if before else 0):
            raise JobError('production_limit', 'Too many child jobs')

    @staticmethod
    def _generations(shot):
        # Reconnects waiting for a pause to end already own their next generation.
        return shot['generation'] + sum(1 for group in shot['pending'] if group and group[0]['job'] is None)

    def start(self, request, *, by='agent', ref=None, local=True, client=None):
        _domain(production._actor, by)
        request = deepcopy(request)
        request.setdefault('director', by if by in ('agent', 'builtin') else 'agent')
        alias = request.pop('ref', None)
        if ref and alias and ref != alias:
            raise JobError('idempotency_conflict', 'Conflicting keys')
        ref = ref or alias
        began, asked = time.monotonic(), request
        request = self._recorded(request, local=local)  # Reads files, so not under the lock.
        single_seconds = self._single_seconds(request)  # May wait too.
        self._english(request.get('screenplay'), began)  # May wait too, within the call's time.
        with self.changed:
            digest, replay = self._receipt('start', dict(request=asked, by=by), ref, client)
            if replay is not None:
                return replay
            identity = 'd' + uuid.uuid4().hex[:12]
            state = _domain(production.new, identity, request, now=iso(self.jobs.clock()), single_seconds=single_seconds)
            # new() only takes director, not the initiating actor. Attribution
            # belongs to this boundary, including the future in-process UI.
            for decision in state['decisions']:
                decision['by'] = by
            for shot in state['shots']:
                for take in shot['takes'] + [t for group in shot['pending'] for t in group]:
                    take['by'] = by
            record = dict(state=state, receipts=[], children={}, tasks={})
            if errors.SESSION.get():
                record['session'] = errors.SESSION.get()
                if self.jobs.for_device(record['session']):
                    record['for_device'] = True
            if self._count(record) > MAX_CHILDREN:
                raise JobError('production_limit', 'Too many child jobs')
            cards = self._cards(state['screenplay'])
            if not local:
                self._material(state, local=False)
            self._chain_parts(state)
            self._preflight(None, record)
            self._prepare_estimates(record)
            if self.gate is not None:
                self.gate('start', by=by, estimate_seconds=self._progress(record)['estimate_seconds'],
                          shape=self._shape(state),
                          refs={},  # the film gets its ID only when the approved call repeats
                          beats=_beats(state['screenplay']),
                          question='Start shooting %s (%d shots)?' % (_quoted(state['title']), len(state['shots'])))
            result = self._view(record)
            if ref:
                record['receipts'].append(dict(key=ref, digest=digest, result=result,
                                               **({'client': client} if client else {})))
            if self.jobs.session_open is not None and record.get('session'):
                self.jobs.session_open(record['session'])  # Deleting a conversation checks for films under this same lock.
            self._save(record)
            if cards:
                self.jobs.cast.used(sorted(cards), identity)
            self._run(identity)
        beats = _beats(state['screenplay'])
        if self.story is not None and by == 'agent' and beats and record.get('session'):
            # Told here, not left to the assistant: it passes the outline and then starts, saying nothing of it (12-21).
            title = ' '.join((state.get('title') or '').split())
            self.story(record['session'], '\n'.join([title] * bool(title) + ['%d. %s' % (i, beat) for i, beat in enumerate(beats, 1)]))
        return deepcopy(result)

    def _english(self, screenplay, began=None):
        """Put the screenplay's prompt texts that are not English into English through the local model (prompt_english),
        before its shots are scheduled. Asked here only when the local model is installed and nothing else is queued (so
        the question is answered at once), for at most ENGLISH_WAIT seconds and within CALL_SECONDS of the call that
        `began`; else asked behind the film, for its later takes. A text left without English goes into the prompt as written. Never fails the call."""
        try:
            from .. import prompt_english
            texts = prompt_english.play_texts(screenplay) if isinstance(screenplay, dict) else []
            if not texts or not self._english_model():
                return
            names = prompt_english.play_names(screenplay)
            about = {p.get('name'): p.get('look') for p in (screenplay.get('characters') or {}).values()
                     if isinstance(p, dict) and isinstance(p.get('name'), str)}
            left = min(ENGLISH_WAIT, CALL_SECONDS - (time.monotonic() - began)) if began is not None else ENGLISH_WAIT
            now = not self.jobs.active() and left >= ENGLISH_LEAST
            from . import builtin_director
            deadline = time.monotonic() + (left if now else 3600)
            stop = lambda: time.monotonic() > deadline or self._closed.is_set()
            ask = builtin_director.JobAsk(_JobTools(self.jobs, 'production:english', stop, self._closed),
                                          timeout=left if now else 3600, stop=stop)
            if now:
                prompt_english.translate(texts, ask, names=names, about=about)
            else:
                threading.Thread(target=prompt_english.translate, args=(texts, ask), kwargs=dict(names=names, about=about),
                                 daemon=True, name='production-english').start()
        except Exception:
            logging.getLogger(__name__).debug('No English for this screenplay', exc_info=True)

    @staticmethod
    def _english_model():
        """Whether the local model is installed (as the canvas's script breakdown asks it)."""
        try:
            from .. import host
            from ..canvas_script_routes import model_installed
            return model_installed(host.server())
        except Exception:
            return False

    @staticmethod
    def _context_next(record, join=False):
        """What a caller should do about a failed child, in the context of this film."""
        state = record['state']
        if state.get('paused'):
            return 'Wait for the user to continue.'
        if state['cancelled'] or state['status'] in ('finished', 'cancelled'):
            return None
        return 'Finish the film again.' if join else 'Reshoot this shot.'

    def _view(self, record):
        value = production.view(record['state'])
        tasks = record.get('tasks', {})
        def contextual(error, join=False):
            error = errors.with_reason(deepcopy(error))
            if error and 'next' in error:
                action = self._context_next(record, join)
                if action:
                    error['next'] = action
                else:
                    del error['next']
            return error
        for shot, internal in zip(value['shots'], record['state']['shots']):
            for take, saved in zip(shot['takes'], internal['takes']):
                take['error'] = contextual(saved.get('error'))
                take['task'] = tasks.get(take['job'])
                take['qa'] = deepcopy(record.get('qa', {}).get(take['job']))
        if value['join'] is not None:
            ref = record['state']['current_join']
            join = next(j for j in record['state']['joins'] if j['ref'] == ref)
            value['join'].update(ref=ref, task=tasks.get(ref), error=contextual(join['error'], True))
        projects = record.get('projects') or {}
        for output in value['outputs']:
            output['project_id'] = (projects.get(output['job']) or {}).get('id')
        value['stalled'] = errors.with_reason(deepcopy(record.get('stalled')))
        if self._director_stopped(record):
            value['director_stopped'] = True
        value['progress'] = self._progress(record)
        value['over_budget'] = self._elapsed_budget(value['progress'])
        error, _ = failure(value)
        value['error_zh'], value['error_en'] = (errors.failure_reason(error), errors.failure_reason_en(error)) if error else (None, None)
        return value

    def get(self, identity, *, since=None, wait=0, compact=True):
        schema.validate(schema.drama_schema('get'), dict(wait=wait, **({'since': since} if since is not None else {})))
        deadline = time.monotonic() + min(wait, MAX_WAIT)
        with self.changed:
            while self._record(identity)['state']['revision'] == since:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.changed.wait(remaining)
            return self._reply(identity, since, compact)

    def size(self, identity):
        """The width and height of a film: its first shot's canvas, or None for each when that cannot be told."""
        with self.changed:
            shape = self._shape(self._record(identity)['state'])
        return shape.get('width'), shape.get('height')

    def _reply(self, identity, since, compact):
        record = self._record(identity)
        changed = record['state']['revision'] != since
        if not changed and compact:
            progress = self._progress(record)
            value = dict(id=identity, revision=since, changed=False, status=record['state']['status'],
                        paused=deepcopy(record['state'].get('paused')), fraction=progress['fraction'],
                        elapsed_seconds=progress['elapsed_seconds'])
            state = record['state']
            join = next((j for j in state['joins'] if j['ref'] == state['current_join']), None)
            error, _ = failure(dict(stalled=record.get('stalled'), join=join, shots=state['shots'],
                                    director_stopped=self._director_stopped(record)))
            if error:
                value.update(errors.reasons(error))
            return value
        return dict(self._view(record), changed=changed)

    async def get_async(self, identity, *, since=None, wait=0, compact=True):
        """Long wait on the event loop: no thread is held, and callers over the cap get the current state."""
        schema.validate(schema.drama_schema('get'), dict(wait=wait, **({'since': since} if since is not None else {})))
        def read():
            return asyncio.to_thread(self.get, identity, since=since, wait=0, compact=compact)
        wait = min(wait, MAX_WAIT)
        if since is None or wait <= 0:
            return await read()
        loop = asyncio.get_running_loop()
        slot = (loop, asyncio.Event())
        with self._waiter_lock:
            if sum(len(row) for row in self._waiters.values()) >= MAX_WAITERS:
                slot = None
            else:
                self._waiters.setdefault(identity, set()).add(slot)
        if slot is None:
            return await read()
        try:
            deadline = loop.time() + wait
            while True:
                slot[1].clear()  # A save after this read sets it again.
                result = await read()
                left = deadline - loop.time()
                if result['changed'] or left <= 0:
                    return result
                try:
                    await asyncio.wait_for(slot[1].wait(), left)
                except asyncio.TimeoutError:
                    pass
        finally:
            with self._waiter_lock:
                self._waiters.get(identity, set()).discard(slot)
                if not self._waiters.get(identity, True):
                    del self._waiters[identity]

    def delete(self, identity, *, by='user', ref=None, client=None):
        """Remove a finished or cancelled film: its record (script, shots, prompts) and the finished jobs of its takes,
        cut down to the whitelist. Only the user may; a film still being made is refused. The works stay in the library."""
        if by != 'user':
            raise JobError('not_allowed', 'Only the user may delete a film')
        with self.changed:
            record = self._record(identity)
            if record['state']['status'] not in ('finished', 'cancelled'):
                raise JobError('conflict', 'This film is still being made')
            children = [key for key, row in self.jobs.jobs.items()
                        if (row.get('parent') or {}).get('production') == identity]
            if any(self.jobs.jobs[key]['status'] not in DONE for key in children):
                raise JobError('conflict', 'This film still has work running')
            path = self.directory / (identity + '.json')
            path.unlink(missing_ok=True)
            self.records.pop(identity, None)
            self.jobs.forget_rows(children)
            self.changed.notify_all()
            return dict(id=identity, deleted=True)

    def delete_session(self, sid):
        """After a conversation is deleted: its finished films go too. Returns their ids."""
        with self.changed:
            gone = [identity for identity, record in self.records.items()
                    if record.get('session') == sid and record['state']['status'] in ('finished', 'cancelled')]
            for identity in gone:
                try:
                    self.delete(identity)
                except JobError:
                    pass
        return gone

    def list(self, *, status='all', limit=50):
        with self.changed:
            rows = sorted(self.records.values(), key=lambda r: (r['state']['updated_at'], r['state']['id']), reverse=True)
            if status == 'active':
                rows = [r for r in rows if r['state']['status'] not in ('finished', 'cancelled')]
            result = []
            for record in rows[:limit]:
                view = self._view(record)
                shot = next((s for s in view['shots'] if s['chosen'] is None), view['shots'][-1])
                result.append(dict(id=view['id'], title=view['title'], status=view['status'], revision=view['revision'],
                    shot=shot['index'], shots=len(view['shots']), next=view['todo'][0] if view['todo'] else None,
                    paused=view['paused'], stalled=view['stalled'], session=record.get('session'), error_zh=view['error_zh'], error_en=view['error_en']))
            return result

    def _mutate(self, action, identity, *, by, ref=None, client=None, limit=None, owner=None, **values):
        with self.changed:
            record = self._record(identity)
            if action in ('choose', 'reshoot', 'finish', 'join'):
                _domain(production._editable, record['state'], by)
            if action in ('pause', 'resume') and by != 'user':
                _domain(production._pause_guard, record['state'], by)
            digest, replay = self._receipt(identity + ':' + action, dict(by=by, **values), ref, client)
            if replay is not None:
                return replay
            draft = deepcopy(record)
            state = draft['state']
            if owner is not None and state.get('paused'):      # a paused film belongs to the one who goes on with it
                draft.pop('for_device', None)
                if owner:
                    draft['for_device'] = True
            _domain(getattr(production, action), state, by=by, now=iso(self.jobs.clock()), **values, **(limit or {}))
            if action == 'reshoot':
                # A new length can take a run of continuing shots past its parts. A film started before this check
                # may already hold such a run: refuse what this reshoot adds, and a reshoot of the shot that goes
                # past the limit (its takes would fail), but not a reshoot elsewhere in that film.
                before = {row['path'] for row in self._chain_problems(record['state'])}
                own = '/screenplay/shots/%d/continue' % (production._shot(state, values['shot'])['index'] - 1)
                added = [row for row in self._chain_problems(state) if row['path'] not in before or row['path'] == own]
                if added:
                    _domain(production._invalid, added)
            # The next advance is part of this operation: if it cannot run, nothing changes.
            self._preflight(record, draft)
            self._prepare_estimates(draft)
            result = self._view(draft)
            if action == 'reshoot':
                previous = {t['job'] for _, t in self._takes(record['state'])}
                estimates = [draft['estimates'].get(t['job'], {}).get('seconds')
                             for s, t in self._takes(state) if s['id'] == values['shot'] and t['job'] not in previous]
                known = bool(estimates) and all(e is not None for e in estimates)
                if known and sum(estimates) >= 600:
                    result['over_budget'] = dict(reason='reshoot', shot=values['shot'], estimate_seconds=sum(estimates))
                if self.gate is not None:
                    shot = next(s for s in state['shots'] if s['id'] == values['shot'])
                    self.gate('reshoot', by=by, estimate_seconds=sum(estimates) if known else None,
                              refs=dict(drama=identity, shot=shot['id']), shape=self._shape(state, shot['id']),
                              question='Reshoot shot %d of %s?' % (shot['index'], _quoted(state['title'])))
            if ref:
                draft['receipts'].append(dict(key=ref, digest=digest, result=result,
                                              **({'client': client} if client else {})))
            self._save(draft)
            self._run(identity)
            return deepcopy(result)

    def choose(self, identity, shot, take, *, by='agent', ref=None, **kwargs):
        return self._mutate('choose', identity, shot=shot, take=take, by=by, ref=ref, **kwargs)

    def reshoot(self, identity, shot, *, by='agent', ref=None, **kwargs):
        began = time.monotonic()
        seconds = self._reshoot_seconds(identity, shot, kwargs.get('changes'))
        changes = kwargs.get('changes')
        if isinstance(changes, dict):
            self._english(dict(shots=[changes]), began)   # new words for the shot: their English first (may wait)
        return self._mutate('reshoot', identity, shot=shot, by=by, ref=ref, limit=dict(single_seconds=seconds), **kwargs)

    def finish(self, identity, *, by='agent', ref=None, **kwargs):
        return self._mutate('finish', identity, by=by, ref=ref, **kwargs)

    def join(self, identity, *, by, ref=None, **kwargs):
        """Join the film as film() offers it (production.join): nothing when its takes are those of the last join."""
        return self._mutate('join', identity, by=by, ref=ref, **kwargs)

    def film(self, identity):
        """production.film for the page. A first join is offered only when nobody is at work on the film: the built-in
        director joins it by itself, and an assistant joins it right after its last choice."""
        with self.changed:
            record = self._record(identity)
            state = record['state']
            value = production.film(state)
            if value['state'] == 'first' and not value['error']:
                _, gave_up = self._directors.get(identity, (None, None))
                at_work = self._directing(identity) and gave_up != state['revision'] and not record.get('stalled')
                if at_work or self.jobs.clock() - _seconds(state['updated_at']) < QUIET_SECONDS:
                    value['state'] = None
            return dict(value, later=production.selectable(state))

    def cancel(self, identity, *, by='agent', ref=None, client=None):
        return self._mutate('cancel', identity, by=by, ref=ref, client=client)

    def pause(self, identity, *, by, ref=None, client=None):
        return self._mutate('pause', identity, by=by, ref=ref, client=client)

    def resume(self, identity, *, by, ref=None, client=None, for_device=False):
        return self._mutate('resume', identity, by=by, ref=ref, client=client, owner=for_device if by == 'user' else None)

    def pause_session(self, session):
        paused = []
        with self.changed:
            for identity, record in list(self.records.items()):
                state = record['state']
                if (record.get('session') == session and not state.get('paused') and not state['cancelled']
                        and state['status'] not in ('finished', 'cancelled')):
                    try:
                        self.pause(identity, by='user')
                        paused.append(identity)
                    except JobError:
                        pass
        return paused

    def tick(self):
        with self.changed:
            for identity in list(self.records):
                if self._held(identity):
                    continue
                self._run(identity)
                self._direct(identity)

    def _unfinished(self, state):
        return not state.get('paused') and not state['cancelled'] and state['status'] not in ('finished', 'cancelled')

    def held_child(self, row):
        """Whether this job belongs to a film that goes no further because the device it was started for may not (jobs.device_held)."""
        record = self.records.get((row.get('parent') or {}).get('production'))
        return record is not None and self._unfinished(record['state']) and self.jobs.device_held(record)

    def _held(self, identity):
        """A film started for a device that may not use the assistant any more: the take being made is finished, then the
        film is paused, and the person at this computer may go on with it."""
        record = self.records[identity]
        if not self._unfinished(record['state']) or not self.jobs.device_held(record):
            return False
        if any((row.get('parent') or {}).get('production') == identity and (row['status'] != 'waiting' or row.get('_dispatching'))
               for row in self.jobs.active()):
            return True
        self._run(identity)         # what was finished is noted first; what this hands in waits, and the pause ends it
        try:
            self.pause(identity, by='user')
        except JobError as error:
            logging.getLogger(__name__).warning('A film could not be paused (%s)', error.code)
        return True

    def close(self, wait=2.0):
        """Stop the built-in directors; a question already queued is cancelled by its own wait.

        Each director is given a short while to finish the step it is on, so nothing writes after the close.
        """
        self._closed.set()
        deadline = time.monotonic() + wait
        for thread, _ in list(self._directors.values()):
            if thread is not None and thread is not threading.current_thread():
                thread.join(max(0.0, deadline - time.monotonic()))

    def _directing(self, identity):
        """Whether the built-in director should be choosing for this film now."""
        record = self.records.get(identity)
        if record is None or self._closed.is_set():
            return False
        state = record['state']
        return (state['director'] == 'builtin' and not state.get('paused') and not state['cancelled']
                and state['status'] in ('shooting', 'needs_choice', 'ready')
                and not (state['status'] == 'ready' and production.left_to_user(state)))

    def _direct(self, identity):
        """Keep one built-in director running for a film that chose it, through pauses and restarts.

        The director keeps no state of its own: it reads the film each time, so a new thread picks up where the
        last one left off. One that gave up is started again only after the film changes.
        """
        if not self._directing(identity) or self.records[identity].get('stalled'):
            return
        thread, gave_up = self._directors.get(identity, (None, None))
        if thread is not None and thread.is_alive():
            return
        if gave_up is not None and gave_up == self.records[identity]['state']['revision']:
            return
        thread = threading.Thread(target=self._director, args=(identity,), daemon=True, name='director-' + identity)
        self._directors[identity] = (thread, None)
        thread.start()

    def _director_stopped(self, record):
        """Whether the built-in director gave this film up and waits for it to change: the user chooses, or changes it."""
        state = record['state']
        gave_up = self._directors.get(state['id'], (None, None))[1]
        return gave_up is not None and gave_up == state['revision'] and self._directing(state['id'])

    def _noted(self, identity, step):
        """One choice, reshoot or join of the built-in director as a finished step of the film's conversation."""
        session = (self.records.get(identity) or {}).get('session')
        if self.note is None or not session:
            return
        refs = dict(drama=identity, **({'shot': step['shot']} if step.get('shot') else {}))
        if step['action'] == 'choose':
            chosen = next((s.get('chosen') for s in self.records[identity]['state']['shots'] if s['id'] == step['shot']), None)
            if type(chosen) is int:
                refs['take'] = chosen
        try:
            self.note(session, dict(type='step', tool='freevideo_drama_' + step['action'], summary=step['reason'],
                                    state='done', refs=refs))
        except Exception as error:  # noqa: BLE001 - a conversation that is gone or full never stops the film
            logging.getLogger(__name__).warning('A step of the built-in director was not written to the conversation: %s',
                                                getattr(error, 'code', None) or type(error).__name__, exc_info=True)

    def _director(self, identity):
        from . import builtin_director
        stop = lambda: not self._directing(identity)
        ask = builtin_director.JobAsk(_JobTools(self.jobs, 'production:' + identity, stop, self._closed), stop=stop)
        gave_up = None
        try:
            for step in builtin_director.run(_JobDirectorAdapter(self), identity, ask=ask, stop=stop):
                if step['action'] == 'error':
                    gave_up = step['reason']
                else:
                    self._noted(identity, step)
        except Exception as error:  # noqa: BLE001 - a director that fails leaves the film to the user
            gave_up = type(error).__name__
        if gave_up is not None:
            logging.getLogger(__name__).warning('The built-in director stopped (%s); it starts again when the film changes',
                                                gave_up)
        with self.changed:
            record = self.records.get(identity)
            if gave_up is not None and record is not None:
                self._directors[identity] = (None, record['state']['revision'])
            else:
                self._directors.pop(identity, None)

    def _bump(self, draft):
        draft['state']['revision'] += 1
        draft['state']['updated_at'] = iso(self.jobs.clock())

    def _run(self, identity):
        """Advance one film; a failure stalls only that film and is retried on the next tick."""
        if self._unopened(identity):
            return
        try:
            self._advance(identity)
        except Exception as error:  # noqa: BLE001 - one film must never stop the others
            logging.getLogger(__name__).warning('A film could not advance (%s); other films continue',
                                                type(error).__name__)
            stalled = self._stalled(error)
            record = self._record(identity)
            if (record.get('stalled') or {}).get('code') != stalled['code']:
                draft = deepcopy(record)
                draft['stalled'] = stalled
                self._bump(draft)
                self._save(draft)
        else:
            record = self._record(identity)
            if record.get('stalled'):
                draft = deepcopy(record)
                del draft['stalled']
                self._bump(draft)
                self._save(draft)

    def _unopened(self, identity):
        """Whether a task of the film could not be read at the start (Jobs.unopened). It is not gone: taken for that, its
        shot would be filmed again beside it. The film stands still and goes on after the next start, when it is read. Of
        a submission without its answer it is not known which task it was."""
        record = self._record(identity)
        return bool(self.jobs.unopened) and (bool(record.get('submitting'))
                                             or not self.jobs.unopened.isdisjoint(record.get('tasks', {}).values()))

    def _interrupted(self, identity):
        """A submission marked before a restart whose child Jobs never recorded: accepted or not is unknown."""
        record = self._record(identity)
        children = self._jobs(identity)
        lost = [r for r in record.get('submitting', []) if r not in children and r not in record['children']]
        if not lost:
            return
        draft = deepcopy(record)
        for ref in lost:
            draft['children'][ref] = dict(status='failed', result=None, error=errors.build('submit_interrupted'))
        marked = [r for r in draft['submitting'] if r not in lost]
        if marked:
            draft['submitting'] = marked
        else:
            draft.pop('submitting', None)
        self._save(draft)

    def _advance(self, identity):
        self._interrupted(identity)
        record = self._record(identity)
        draft = deepcopy(record)
        actions = production.advance(draft['state'], self._children(record), now=iso(self.jobs.clock()))
        self._prepare_estimates(draft)
        if draft != record:
            self._save(draft)
        # Terminal films may still have unacknowledged cancels or older joins.
        for action in actions:
            self._execute(identity, action)
        record = self._record(identity)
        draft = deepcopy(record)
        tasks = {ref: row['id'] for ref, row in self._jobs(identity).items()}
        if tasks != record.get('tasks', {}):
            draft['tasks'] = tasks
            # Task links are an executor-owned part of the public board, so
            # they also wake since/revision readers even before jobs run.
            self._bump(draft)
        # A submission marker is only needed until the child or its rejection receipt exists.
        marked = [r for r in record.get('submitting', []) if r not in tasks and r not in record['children']]
        if marked != record.get('submitting', []):
            if marked:
                draft['submitting'] = marked
            else:
                draft.pop('submitting', None)
        over_budget = self._elapsed_budget(self._progress(draft)) is not None
        if over_budget != record.get('elapsed_over_budget', False):
            draft['elapsed_over_budget'] = over_budget
            self._bump(draft)  # Wake since/wait readers when the elapsed reminder appears or clears.
        if draft != record:
            self._save(draft)
        self._projects(identity)
        self._inspect_takes(identity)

    def _projects(self, identity):
        """Open every finished film as an editing project too, cut at its shots; the MP4 stays as it was.

        One try per film: a computer whose editor cannot run (or any other failure) keeps only the MP4."""
        record = self._record(identity)
        for output in record['state']['outputs']:
            join = output['job']
            if (record.get('projects') or {}).get(join, {}).get('done') or not output.get('library_id'):
                continue
            try:
                project = self._project(record, output)
                saved = dict(id=project['id'], done=True)
            except Exception as error:  # noqa: BLE001 - the film is finished either way
                logging.getLogger(__name__).warning('A finished film was not opened as a project (%s)',
                                                    getattr(error, 'code', type(error).__name__))
                saved = dict(id=None, done=True)
            draft = deepcopy(self._record(identity))
            draft.setdefault('projects', {})[join] = saved
            self._bump(draft)
            self._save(draft)
            record = self._record(identity)

    def _project(self, record, output):
        """Create (or find again by its key) the project of one output and cut it where each shot begins."""
        from .. import comfy_editor
        projects, state, join = self.jobs.projects, record['state'], output['job']
        source = 'work:' + output['library_id']
        info = comfy_editor.sources(projects.root, [source])[source]
        if info['missing'] or not info['frames']:
            raise JobError('source_missing', 'The finished film is not available.')
        name = (state.get('title') or '').strip() or state['id']
        project = projects.create(dict(project=dict(name=name, width=info['width'], height=info['height'])),
                                  ref='film:' + join)['project']
        def picture():
            return sorted((c for c in project['tracks'][0]['clips']), key=lambda c: c['start'])
        def edit(operations):
            return projects.operations(project['id'], dict(revision=project['revision'], operations=operations))['project']
        if not picture():
            project = edit([dict(op='insert', source=source, at=0)])
        shots = self._shot_frames(record, join, info['frames'])
        if len(picture()) == 1 and len(shots) > 1:
            clip = picture()[0]
            # From the last cut back: the left part keeps its id, so each cut still names the same clip.
            cuts = [f for f, _ in shots[1:] if clip['start'] < f < clip['start'] + clip['frames']]
            if cuts:
                project = edit([dict(op='split', clip_ids=[clip['id']], frame=f) for f in reversed(cuts)])
        notes = [dict(op='note', clip_ids=[c['id']], text=text)
                 for c, (_, text) in zip(picture(), shots) if text and not c.get('note')]
        if notes and len(picture()) == len(shots):
            project = edit(notes)
        return project

    def _shot_frames(self, record, join, frames):
        """[(first frame, note)] of each shot in the joined film, from the assembly's own clip list.

        A crossfade is cut in its middle. Without that list the film is one part with no note."""
        state = record['state']
        saved = next((j for j in state['joins'] if j['ref'] == join), None)
        result = (self._children(record).get(join) or {}).get('result') or {}
        clips = result.get('clips') if isinstance(result, dict) else None
        if saved is None or not isinstance(clips, list):
            return [(0, '')]
        counts = [len((saved.get('pieces') or {}).get(shot['id']) or ()) or 1 for shot in state['shots']]
        if sum(counts) != len(clips) or len(counts) != len(saved['takes']):
            return [(0, '')]
        starts = [round(float(clip.get('output_start') or 0) * 24) for clip in clips]
        rows, index = [], 0
        for shot, count in zip(state['screenplay']['shots'], counts):
            first = starts[index]
            if index:  # where the previous clip still shows: half of that overlap goes to each side
                first += max(0, starts[index - 1] + int(clips[index - 1].get('frames') or 0) - first) // 2
            if not 0 <= first < frames:
                return [(0, '')]
            # The screenplay as last reshot; a note is one line of at most 120 characters.
            rows.append((first, drama.words(shot)[:120]))
            index += count
        return rows

    def _inspect_takes(self, identity):
        """Start the picture and sound check of each finished take that has none; it runs off the lock.

        Only the built-in director reads the result, so films run by an agent are left alone.
        """
        record = self._record(identity)
        if record['state']['director'] != 'builtin':
            return
        for shot in record['state']['shots']:
            for take in shot['takes']:
                job = take['job']
                if (take['state'] != 'succeeded' or take['stale']
                        or job in record.get('qa', {}) or (identity, job) in self._inspecting):
                    continue
                if not take['library_id']:
                    # Nothing to open: pass it as unchecked, or the judge would wait on it forever.
                    draft = deepcopy(self._record(identity))
                    draft.setdefault('qa', {})[job] = dict(error='NoVideo', problems=[], notes=[], ok=True)
                    self._bump(draft)
                    self._save(draft)
                    continue
                self._inspecting.add((identity, job))
                lines = [row['line'] for row in shot.get('lines') or [] if row.get('line')]
                made = take.get('spec') or {}
                prompt = made.get('prompt')
                # A prompt that is not text (taken from another job) says nothing about its cuts.
                planned = [t for t in spec.cut_times(prompt) if t > 0] if isinstance(prompt, str) else None
                given = made.get('media') or {}
                threading.Thread(target=self._inspect, daemon=True, args=(
                    identity, job, take['library_id'], shot.get('seconds'), lines, planned,
                    self._frame_file(given.get('first')), self._frame_file(given.get('last')), take_qa.speaks(prompt))).start()

    def _frame_file(self, item):
        """The file of a given frame image that sits in the input folder, else None (other sources are not checked)."""
        name = item.get('file') if isinstance(item, dict) else None
        if not isinstance(name, str):
            return None
        try:
            return self.jobs.port.input_path(name)
        except (OSError, ValueError, TypeError):
            return None

    def _inspect(self, identity, job, library, seconds, lines, planned=None, first=None, last=None, spoken=False):
        try:
            with self.jobs.cpu:
                result = take_qa.check(self.jobs.port.library_video(library), seconds=seconds,
                                       lines=lines, transcribe=self.transcribe, planned=planned, first=first, last=last, spoken=spoken)
        except Exception as error:  # noqa: BLE001 - a failed check must not block the film; the judge sees it as unchecked
            logging.getLogger(__name__).warning('A take could not be checked (%s)', type(error).__name__)
            result = dict(error=type(error).__name__, problems=[], notes=[], ok=True)
        with self.changed:
            self._inspecting.discard((identity, job))
            if identity not in self.records:
                return
            draft = deepcopy(self._record(identity))
            draft.setdefault('qa', {})[job] = result
            self._bump(draft)
            self._save(draft)

    def _execute(self, identity, action):
        """Carry out one action; True when it changed a child, a receipt or a tombstone."""
        record = self._record(identity)
        children = self._jobs(identity)
        if 'cancel' in action:
            ref = action['cancel']
            changed = False
            if ref not in record['children']:
                draft = deepcopy(record)
                draft['children'][ref] = dict(status='cancelled', result=None, error=None)
                self._save(draft)  # tombstone before calling Jobs, even with no child
                changed = True
            child = children.get(ref)
            if child and child['status'] not in DONE:
                before = child['status']
                self.jobs.cancel(child['id'])
                changed = changed or child['status'] != before
            return changed
        item = deepcopy(action.get('submit') or action['join'])
        ref = item.pop('ref')
        if ref in children or ref in record['children']:
            return False
        if ref in record.get('submitting', ()):
            # Marked in an earlier run, but Jobs has no such child: whether it was accepted is unknown.
            failure = errors.build('submit_interrupted')
        else:
            try:
                if len(set(children) | set(record['children'])) >= MAX_CHILDREN:
                    raise JobError('production_limit', 'Too many child jobs')
                if 'join' in action:
                    parts = item.get('pieces') or {}
                    shots = {t['job']: s['id'] for s in record['state']['shots'] for t in s['takes']}
                    clips = []
                    for r in item['takes']:
                        rows = parts.get(shots.get(r))
                        clips += ([dict(from_job=children[x['job']]['id'], **_on_frames(x['start'], x['end'])) for x in rows]
                                  if rows else [children[r]['id']])
                    item = dict(kind='assemble', clips=clips, transition=item['transition'],
                                transition_seconds=record['state']['screenplay'].get('transition_seconds', .5))
                    label = _film_name(record['state'], ref, action['join'].get('name'))
                    if label:
                        if not action['join'].get('name'):
                            from .. import canvas_origin
                            canvas_origin.shortened(record['state'].get('title') or '', label)
                        item['label'] = label
                else:
                    take = next(t for s in record['state']['shots'] for t in s['takes'] if t['job'] == ref)
                    if take['generation'] > MAX_GENERATION:
                        raise JobError('reshoot_limit', 'Too many generations')
                    if item.get('continue_from'):
                        source = children[item['continue_from']['ref']]
                        item['continue_from'] = dict(from_job=source['id'])
                    resolved = self._cast(record['state'], take, item)
                spec.check(item, local=True)  # The same policy as Jobs.submit for in-process callers.
                marker = deepcopy(self._record(identity))
                marker['submitting'] = list(marker.get('submitting', [])) + [ref]
                if 'submit' in action:
                    shot = next(s for s in marker['state']['shots'] if any(t['job'] == ref for t in s['takes']))
                    marker.setdefault('estimates', {})[ref] = self._take_estimate(marker['state'], shot, take, item)
                else:
                    try:
                        marker['join_estimate'] = self._join_estimate(marker['state'])
                    except Exception:
                        marker['join_estimate'] = dict(seconds=None, basis=None, reason='unavailable')
                if 'submit' in action and resolved['cast_reference'] is not None:
                    # The board shows which revision of each card this take used.
                    saved = next(t for s in marker['state']['shots'] for t in s['takes'] if t['job'] == ref)
                    saved.update(cast=dict(resolved['cards']), cast_reference=resolved['cast_reference'],
                                 cast_omitted=list(resolved['omitted']),
                                 cast_voice_omitted=list(resolved['voice_omitted']),
                                 cast_missing=list(resolved['missing']),
                                 cast_pictures_each=pictures_each(resolved))
                self._save(marker)  # Durable before Jobs may accept it.
                self.jobs.submit(item, client='production:' + identity, parent=dict(production=identity, ref=ref))
            except spec.SpecError as error:
                failure = errors.validation(error.errors)
            except JobError as error:
                failure = error.view()
            else:
                return True
        draft = deepcopy(self._record(identity))
        draft['children'][ref] = dict(status='failed', result=None, error=failure)
        marked = [r for r in draft.get('submitting', []) if r != ref]
        if marked:
            draft['submitting'] = marked
        else:
            draft.pop('submitting', None)
        self._save(draft)
        return True

    def _cast(self, state, take, item):
        """Read the cast cards now, at submission: later takes and reshoots use the cards as they are then."""
        play = state['screenplay']
        shot = next(s for s in state['shots'] if any(t['job'] == take['job'] for t in s['takes']))
        resolved = self._carry(play, play['shots'][shot['index'] - 1], self._current(play), item,
                               continues=shot['continues'])
        if resolved['cast_reference'] is None:
            return resolved
        if resolved['references']:
            item['media'] = dict(references=self._own(item) + deepcopy(resolved['references']))
        if resolved['prefix']:
            item['prompt'] = drama.with_cast(item['prompt'], resolved)
        item['metadata'] = dict(item.get('metadata') or {}, cast=dict(resolved['cards']),
                                cast_reference=resolved['cast_reference'])
        return resolved

    @staticmethod
    def _own(item):
        """The pictures the shot itself names; the cast cards are added after them."""
        return deepcopy(((item or {}).get('media') or {}).get('references') or [])

    def _carry(self, play, shot, cards, item, *, continues):
        """The cast a shot carries: each person's sheet and face close-up on every device (one picture a person when
        a continuing shot has several people). Plan previews and submissions both come here, so they agree."""
        return drama.cast_references(play, shot, cards, continues=continues)

    def _current(self, play):
        """Cards as they are now; a card deleted since the film started is None (the shot uses text)."""
        cast = getattr(self.jobs, 'cast', None)
        identities = {p['card'] for p in (play.get('characters') or {}).values()
                      if isinstance(p, dict) and isinstance(p.get('card'), str)}
        return {i: cast.snapshot(i) if cast is not None else None for i in identities}

    def sheet(self, identity, shot, *, frames=None):
        """Return bytes in process; HTTP converts these to inline image content.

        Without a count each take shows one frame per second: H3 may caption a spoken line for only a
        second or so, which a sparser sheet steps over.
        """
        from . import media
        if frames is not None:
            schema.validate(schema.drama_schema('sheet'), dict(frames=frames))
        with self.changed:
            record = self._record(identity)
            row = _domain(production._shot, record['state'], shot)
            takes = [(t['take'], t['library_id'], t.get('seconds')) for t in row['takes']
                     if t['state'] == 'succeeded' and not t['stale']]
            parent = production._parent(record['state'], row)
            previous = parent['library_id'] if parent else None
        result, gone = dict(takes=[], previous=None), []
        self.directory.mkdir(parents=True, exist_ok=True)
        with self.jobs.cpu, tempfile.TemporaryDirectory(dir=self.directory) as folder:
            for number, library, seconds in takes:
                if not library:
                    raise JobError('no_video', 'Take has no saved video')
                video = self._kept_video(library)
                if video is None:
                    gone.append(number)
                    continue
                output = Path(folder) / ('take-%d.jpg' % number)  # media never overwrites a finished file
                count = frames or min(SHEET_MOST, max(SHEET_LEAST, math.ceil(seconds or 0)))
                media.contact_sheet(video, output, count=count, columns=min(4, count))
                result['takes'].append(dict(take=number, image=output.read_bytes()))
            previous = self._kept_video(previous) if previous else None
            if previous is not None:
                output = Path(folder) / 'previous.png'
                self.jobs.port.extract_frame(previous, output, 'last')
                result['previous'] = output.read_bytes()
        if gone:
            result['gone'] = gone    # takes deleted from the library since: never chosen
        return result

    def _kept_video(self, library):
        """The saved video of a take, or None when it was deleted from the library."""
        try:
            return self.jobs.port.library_video(library)
        except JobError as error:
            if error.code != 'invalid_media':
                raise
            return None

    def segments(self, identity, shot):
        """The picture cuts of each usable take of a shot, with each part checked: what the director needs to
        take the best part of every cut from different takes."""
        from . import cut_pick
        with self.changed:
            record = self._record(identity)
            row = _domain(production._shot, record['state'], shot)
            takes = [(t['take'], t['library_id'], t.get('seconds'), (t.get('spec') or {}).get('prompt'),
                      (record.get('qa') or {}).get(t['job'])) for t in row['takes']
                     if t['state'] == 'succeeded' and not t['stale']]
        result = []
        with self.jobs.cpu:
            for number, library, seconds, prompt, qa in takes:
                if not library or not (qa or {}).get('ok', False):
                    continue
                path = self._kept_video(library)
                if path is None:
                    continue
                wanted = [t for t in spec.cut_times(prompt) if t > 0]
                if not wanted:
                    continue  # no numbered cuts in the prompt: this take is only ever used whole
                cuts = cut_pick.detect_cuts(path, wanted)
                if None in cuts:
                    continue  # A cut the prompt asks for is not in this take: its parts cannot be matched to the others.
                total = float(seconds) if seconds else None
                if total is None:
                    continue
                bounds = [0.0] + cuts + [total]
                spoken = take_qa.speaks(prompt)
                checks = [cut_pick.segment_qa(path, bounds[i], bounds[i + 1], spoken)['ok'] for i in range(len(bounds) - 1)]
                result.append(dict(take=number, path=str(path), cuts=cuts, seconds=total, qa=checks))
        return result

    def segments_view(self, identity, shot):
        """What an agent needs to take the best part of every cut from different takes: for each usable take its
        cuts, length and the check of each part, and how every join between two takes would sound at each cut.
        Parts and joins use take numbers; finish takes {shot: [{take, start, end}]} (or choose takes pieces)."""
        from . import cut_pick
        rows = self.segments(identity, shot)
        takes = [dict(take=r['take'], cuts=r['cuts'], seconds=r['seconds'], parts_ok=r['qa']) for r in rows]
        joins = []
        with self.jobs.cpu:
            for a in rows:
                for b in rows:
                    if a['take'] == b['take'] or len(a['cuts']) != len(b['cuts']):
                        continue
                    for k, (end, start) in enumerate(zip(a['cuts'], b['cuts'])):
                        try:
                            heard = cut_pick.seam(a['path'], end, b['path'], start)
                        except Exception:  # noqa: BLE001 - an unreadable sound is no join to recommend
                            continue
                        joins.append(dict(cut=k + 1, out_of=a['take'], into=b['take'], penalty=heard['penalty'],
                                          in_speech=heard['in_speech'], level_step_db=heard['level_db']))
        return dict(shot=shot, takes=takes, joins=joins,
                    rule='A join is not allowed inside speech (in_speech) and a part with parts_ok false is not used.')

    def adapter(self):
        return DirectorAdapter(self)


def _on_frames(start, end, fps=24):
    """A cut time rounded by a caller (2.04 for 2.0416..) would leave one frame of the other scene at the join:
    move both ends to the nearest output frame. The stored values stay as given."""
    a, b = round(start * fps) / fps, round(end * fps) / fps
    return dict(start=a, end=b) if b > a else dict(start=start, end=end)


class _JobTools:
    """The submit, wait and cancel the built-in director's questions use, on the job queue in this process."""
    def __init__(self, jobs, client, stop, closed):
        self.jobs, self.client, self.stop, self.closed = jobs, client, stop, closed

    def submit(self, request):
        return self.jobs.view(self.jobs.submit(request, client=self.client)[0])

    def wait(self, identity, timeout=None):
        deadline = time.monotonic() + max(0., timeout or 0.)
        while True:
            row = self.jobs.get(identity)
            left = deadline - time.monotonic()
            # A paused or cancelled film gives up its question at once, not after the next long wait.
            if row['status'] in DONE or left <= 0 or self.stop() or self.closed.wait(min(.25, left)):
                return self.jobs.view(row)

    def cancel(self, identity):
        return self.jobs.view(self.jobs.cancel(identity))


class DirectorAdapter:
    """Synchronous in-process operations for builtin_director.run.

    Unlike compact HTTP timeouts, the director needs a complete board on every
    get. Both representations share the same wait and durable operations.
    """
    def __init__(self, productions):
        self.productions = productions

    def get(self, identity, *, since=None, wait=0):
        return self.productions.get(identity, since=since, wait=wait, compact=False)

    def __getattr__(self, name):
        if name in ('plan', 'start', 'sheet', 'segments', 'choose', 'reshoot', 'finish', 'cancel', 'pause', 'resume'):
            return getattr(self.productions, name)
        raise AttributeError(name)


class _JobDirectorAdapter(DirectorAdapter):
    """The director's operations when its questions go to the local job queue.

    A question names its pictures instead of carrying them: each contact sheet is kept under the chat images
    by the digest of its bytes, so the same sheet is stored once.
    """
    def sheet(self, identity, shot, *, frames=None):
        from . import attachments
        result = self.productions.sheet(identity, shot, frames=frames)
        def stored(data, suffix):
            name = hashlib.sha256(data).hexdigest() + suffix
            target = attachments.path(self.productions.jobs.port.input_root, name)
            if not target.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary = target.with_name('.sheet-' + uuid.uuid4().hex + '.tmp')
                try:
                    temporary.write_bytes(data)
                    os.replace(temporary, target)
                finally:
                    temporary.unlink(missing_ok=True)
            return dict(file=name)
        takes = [dict(take=t['take'], image=stored(t['image'], '.jpg')) for t in result['takes']]
        previous = stored(result['previous'], '.png') if result['previous'] is not None else None
        return dict(takes=takes, previous=previous, **({'gone': result['gone']} if result.get('gone') else {}))
