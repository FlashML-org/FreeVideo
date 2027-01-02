"""The assistant on the canvas: proposals the user accepts item by item, how far it may go on its own, what waits on the user.

An assistant (the built-in director, an agent over MCP) changes a canvas the same way a page does, with operations
against a revision (canvas_store). When it should ask first it submits a proposal instead: numbered items, each a
list of operations with a note, optionally a run of some cards, and the estimate for those runs. The proposal is
tried whole against the revision it was based on when it arrives, so an item that cannot apply is refused then, not
shown to the user.

Accepting an item applies its operations to the canvas as it is now, as one change, but only when every card, link
and segment the item touches still holds what it held when the proposal was made. If the user (or anyone) changed one
of them meanwhile, the item is not applied: it is marked conflict and names what changed, who changed it and at which
revision. Nothing is overwritten without being said. Reverting an applied item puts back what it replaced, under the
same check. An item that needs an earlier item of the same proposal (it links to a card that item adds) says so.

Nothing here runs a job: an accepted run item is handed back to the caller, which plans and submits it.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time

from . import canvas_prompts, canvas_store
from .canvas_store import CanvasError
from .video_request import new_card

EXPIRE_SECONDS = 24 * 3600
MAX_ITEMS = 64
MAX_NOTE = 500
MAX_SUMMARY = 500
MAX_RETRIES = 8
RUN_SCOPES = ('card', 'segment', 'downstream')
ITEM_STATES = ('pending', 'applied', 'declined', 'reverted', 'conflict')
# How far the assistant may go without asking. finish, the level of a canvas where none was set: it carries the person's
# sentence through to the end and one step takes it back (canvas_store undo_turn). The others are kept for a canvas that
# was set to one.
AUTONOMY = ('finish', 'ask_each', 'ask_before_run', 'budget')
BUDGET_MAX = 24 * 3600
ID = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
PRESENCE_MAX_TTL = 30.0
PRESENCE_AFTER_APPLY = 10.0


def _invalid(path, message):
    return CanvasError('invalid', message, path=path)


def _dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _text(value, path, most, *, required=False):
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > most:
        raise _invalid(path, f'text of 1 to {most} characters')
    return value


def _key(value, path='/key'):
    # The store adds ".<item>" to the caller's key for each item it applies, which must stay within its own limit.
    if not isinstance(value, str) or not canvas_store.KEY.match(value) or len(value) > 100:
        raise _invalid(path, 'an idempotency key of 1-100 letters, digits, ., :, - or _')
    return value


def _area_key(patch):
    return (patch['area'], patch['id'])


WHOLE = ('segments', 'settings')  # replaced as a whole by a patch (its id is null), as in canvas_store


def _value(document, area, identity):
    return document.get(area) if area in WHOLE else document.get(area, {}).get(identity)


def _matches(document, patches):
    # A card's fit is layout, written again by the page that draws it whenever it differs (canvas_store.without_fit).
    return all(canvas_store.without_fit(_value(document, patch['area'], patch['id'])) == canvas_store.without_fit(patch['value'])
               if patch['area'] == 'cards' else _value(document, patch['area'], patch['id']) == patch['value'] for patch in patches)


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=True).encode()).hexdigest()


def _referenced_cards(operations):
    """Cards an item's operations name without changing them: link ends and segment members."""
    cards = set()
    for operation in operations:
        if not isinstance(operation, dict):
            continue
        link = operation.get('link')
        if operation.get('op') == 'link' and isinstance(link, dict):
            for end in ('from', 'to'):
                if isinstance(link.get(end), dict) and isinstance(link[end].get('card'), str):
                    cards.add(link[end]['card'])
        segment = operation.get('segment')
        if operation.get('op') == 'group' and isinstance(segment, dict) and isinstance(segment.get('cards'), list):
            cards.update(c for c in segment['cards'] if isinstance(c, str))
        if operation.get('op') in ('join', 'leave') and isinstance(operation.get('cards'), list):
            cards.update(c for c in operation['cards'] if isinstance(c, str))
    return cards


def dry_run(document, items, now, by=None):
    """Apply each item's operations in order to a copy of `document`.

    Returns, per item, what it replaced (`before`), what it leaves (`after`) and which earlier items it needs.
    Raises CanvasError with the item's path when one does not apply."""
    results, written, added = [], {}, {}
    for index, item in enumerate(items):
        if not item['ops']:
            results.append(dict(before=[], after=[], needs=[]))
            continue
        try:
            document, before, after = canvas_store.dry_run(document, item['ops'], now, by)
        except CanvasError as error:
            # The store names /operations/<n>; the caller sent them as this item's ops.
            if error.path and error.path.startswith('/operations'):
                error.path = f'/items/{index}/ops' + error.path[len('/operations'):]
            raise
        needs = set()
        for patch in before:
            if _area_key(patch) in written:
                needs.add(written[_area_key(patch)])
        for card in _referenced_cards(item['ops']):
            if card in added:
                needs.add(added[card])
        needs.discard(item['n'])
        for patch in after:
            written[_area_key(patch)] = item['n']
            if patch['area'] == 'cards' and patch['value'] is not None and patch['id'] not in added:
                if not any(p['area'] == 'cards' and p['id'] == patch['id'] and p['value'] is not None for p in before):
                    added[patch['id']] = item['n']
        results.append(dict(before=before, after=after, needs=sorted(needs)))
    return results


def differences(document, patches):
    """[{area, id, fields}] for each patch whose value no longer matches the document; fields only for cards and links."""
    found = []
    for patch in patches:
        current = _value(document, patch['area'], patch['id'])
        if current == patch['value']:
            continue
        entry = dict(area=patch['area'], id=patch['id'])
        if isinstance(current, dict) and isinstance(patch['value'], dict):
            entry['fields'] = sorted(name for name in set(current) | set(patch['value'])
                                     if current.get(name) != patch['value'].get(name))
        elif current is None:
            entry['gone'] = True
        elif patch['value'] is None:
            entry['added'] = True
        found.append(entry)
    return found


def patches_to_operations(document, patches):
    """Operations that turn `document` into the state `patches` describe (each patch a whole top-level value).

    Used to revert an applied item through the store, so the revert is an ordinary change: logged, sent to every
    page, undoable. Trash entries follow from remove and restore and are not written directly."""
    operations = []
    cards = [p for p in patches if p['area'] == 'cards']
    links = [p for p in patches if p['area'] == 'links']
    # Links leave before the cards they join; cards come back before the links that join them.
    for patch in links:
        if patch['value'] is None and patch['id'] in document['links']:
            operations.append(dict(op='unlink', id=patch['id']))
    for patch in cards:
        current, wanted = document['cards'].get(patch['id']), patch['value']
        if wanted is None and current is not None:
            operations.append(dict(op='remove', id=patch['id']))
        elif wanted is not None and current is None:
            if patch['id'] in document['trash']:
                operations.append(dict(op='restore', id=patch['id']))
                current = document['trash'][patch['id']]['card']
            else:
                operations.append(dict(op='add', card=new_card(deepcopy(wanted))))
                continue
        if wanted is not None and current is not None:
            # A file's own size is only ever set, never taken away: a proposal that leaves it out keeps it.
            changed = {name: deepcopy(wanted.get(name)) for name in canvas_store.UPDATABLE
                       if name in wanted or (name in current and name != 'natural') if current.get(name) != wanted.get(name)}
            if changed:
                operations.append(dict(op='update', id=patch['id'], set=changed))
    for patch in links:
        if patch['value'] is not None and document['links'].get(patch['id']) != patch['value']:
            if patch['id'] in document['links']:
                operations.append(dict(op='unlink', id=patch['id']))
            operations.append(dict(op='link', link=deepcopy(patch['value'])))
    for patch in patches:
        if patch['area'] == 'settings' and document.get('settings') != patch['value']:
            current, wanted = document.get('settings') or {}, patch['value'] or {}
            changed = {name: deepcopy(wanted.get(name)) for name in set(current) | set(wanted) if current.get(name) != wanted.get(name)}
            if changed:
                operations.append(dict(op='settings', set=changed))
    for patch in patches:
        if patch['area'] != 'segments' or document['segments'] == patch['value']:
            continue
        current = {s['id']: s for s in document['segments']}
        wanted = {s['id']: s for s in patch['value']}
        for identity in current:
            if identity not in wanted or current[identity]['cards'] != wanted[identity]['cards'] \
                    or current[identity].get('production') != wanted[identity].get('production'):
                operations.append(dict(op='ungroup', segment=identity))
        for segment in patch['value']:
            old = current.get(segment['id'])
            if old is None or old['cards'] != segment['cards'] or old.get('production') != segment.get('production'):
                operations.append(dict(op='group', segment=deepcopy(segment)))
                continue
            if old.get('title') != segment.get('title'):
                operations.append(dict(op='title', segment=segment['id'], title=segment.get('title')))
            if old.get('note') != segment.get('note'):
                operations.append(dict(op='describe', segment=segment['id'], note=deepcopy(segment.get('note'))))
    return operations


def _refused(error):
    """An item the canvas no longer takes as it is now (a card it names is gone, a link would now loop)."""
    conflict = dict(reason='invalid', path=error.path, message=error.message)
    if getattr(error, 'reason', None):
        conflict['refused'] = error.reason  # link_refused: unknown_card, self_link or cycle
    return conflict


def _seconds(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= BUDGET_MAX * 30:
        raise _invalid('/seconds', 'seconds from 0')
    return value


def _revisions(value, *, allow_empty=False):
    if not isinstance(value, dict) or (not value and not allow_empty) or len(value) > 256 or any(
            not isinstance(k, str) or not ID.match(k) or isinstance(v, bool) or not isinstance(v, int) or v < 0
            for k, v in value.items()):
        raise _invalid('/revisions', 'cast card revisions {id: revision}')
    return value


def _items(value):
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_ITEMS:
        raise _invalid('/items', f'a list of 1-{MAX_ITEMS} items')
    items = []
    for index, raw in enumerate(value):
        path = f'/items/{index}'
        if not isinstance(raw, dict) or not set(raw) <= {'note', 'ops', 'run'}:
            raise _invalid(path, 'an item {note, ops, run}')
        note = _text(raw.get('note'), path + '/note', MAX_NOTE, required=True)
        ops = raw.get('ops', [])
        if not isinstance(ops, list):
            raise _invalid(path + '/ops', 'a list of operations')
        run = raw.get('run')
        if run is not None:
            if not isinstance(run, dict) or not set(run) <= {'cards', 'scope'}:
                raise _invalid(path + '/run', 'a run {cards, scope}')
            cards = run.get('cards')
            if not isinstance(cards, list) or not cards \
                    or any(not isinstance(c, str) or not ID.match(c) for c in cards):
                raise _invalid(path + '/run/cards', 'the ids of the cards to run')
            scope = run.get('scope', 'card')
            if scope not in RUN_SCOPES:
                raise _invalid(path + '/run/scope', 'a run scope: ' + ', '.join(RUN_SCOPES))
            run = dict(cards=list(dict.fromkeys(cards)), scope=scope)
        if not ops and run is None:
            raise _invalid(path, 'an item that changes the canvas, runs cards, or both')
        items.append(dict(n=index + 1, note=note, ops=deepcopy(ops), run=run, state='pending'))
    return items


def _state(items, created_at, now):
    states = {item['state'] for item in items}
    if states & {'pending', 'conflict'} and now - created_at > EXPIRE_SECONDS:
        return 'expired'  # what was still open can no longer be accepted; what was decided stays decided
    if states <= {'pending'}:
        return 'asked'
    if states <= {'applied'}:
        return 'applied'
    if states <= {'declined', 'reverted'}:
        return 'declined'
    if 'pending' in states or 'conflict' in states:
        return 'partly'
    return 'done'


_LOCKS = {}
_LOCKS_GUARD = threading.Lock()
STEPS_KEEP = 7 * 86400  # how long a decision's answer is kept for a resend of the same key


def _lock_for(path):
    # Decisions read, change and write a proposal row while the canvas store writes to the same file; SQLite allows
    # one writer, so the row cannot stay in a write transaction around the store's write. Every instance on one file
    # in this process shares this lock instead (FreeVideo serves a canvas from one process).
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(str(Path(path).resolve()), threading.RLock())


class Proposals:
    """Proposals of every canvas in tables beside the canvas store. Safe to share between threads; instances on the
    same file in one process share one lock."""

    def __init__(self, store, path=None, *, clock=None, apply=None):
        self.store = store
        # How an accepted item is written: store.apply, or the shared canvas operations' change (which also tells
        # the open pages). Either returns {revision, patches, replayed} and raises stale_revision when behind.
        self.write = apply or store.apply
        self.clock = clock or store.clock
        self.lock = _lock_for(path or store.path)
        self.db = sqlite3.connect(str(path or store.path), timeout=10, isolation_level=None, check_same_thread=False)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA busy_timeout=10000')
        self.db.execute('PRAGMA secure_delete=ON')      # as canvas_store: these are the person's words too
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS assist_proposals (
                canvas TEXT NOT NULL, id TEXT NOT NULL, key TEXT NOT NULL, digest TEXT NOT NULL, by TEXT,
                base_revision INTEGER NOT NULL, summary TEXT, estimate_s REAL, parent TEXT, created_at REAL NOT NULL,
                updated_at REAL NOT NULL, items TEXT NOT NULL,
                PRIMARY KEY (canvas, id), UNIQUE (canvas, key));
            CREATE TABLE IF NOT EXISTS assist_steps (
                canvas TEXT NOT NULL, key TEXT NOT NULL, digest TEXT NOT NULL, result TEXT NOT NULL, at REAL NOT NULL,
                PRIMARY KEY (canvas, key));
            CREATE TABLE IF NOT EXISTS assist_spent (
                canvas TEXT NOT NULL, key TEXT NOT NULL, revision INTEGER NOT NULL, seconds REAL NOT NULL,
                settled INTEGER NOT NULL DEFAULT 0, by TEXT, at REAL NOT NULL, PRIMARY KEY (canvas, key));
            CREATE INDEX IF NOT EXISTS assist_spent_canvas ON assist_spent (canvas, revision);
            CREATE TABLE IF NOT EXISTS assist_version_cast (
                canvas TEXT NOT NULL, card TEXT NOT NULL, version TEXT NOT NULL, revisions TEXT NOT NULL,
                at REAL NOT NULL, PRIMARY KEY (canvas, card, version));
            CREATE TABLE IF NOT EXISTS assist_cast_kept (
                canvas TEXT NOT NULL, card TEXT NOT NULL, version TEXT NOT NULL, revisions TEXT NOT NULL,
                at REAL NOT NULL, PRIMARY KEY (canvas, card, version));
        ''')
        # Earlier versions left these behind when a canvas was removed for good (canvas_store._erase takes them now).
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'canvases'").fetchone():
            for table in store._ASSIST:
                self.db.execute(f'DELETE FROM {table} WHERE canvas NOT IN (SELECT id FROM canvases)')

    def close(self):
        with self.lock:
            self.db.close()

    # Views ------------------------------------------------------------------------------------------------
    def _view(self, row, now=None):
        canvas, identity, _key, _digest, by, base, summary, estimate, parent, created, updated, items = row
        items = json.loads(items)
        shown = [{k: v for k, v in item.items() if k not in ('before', 'after')} for item in items]
        return dict(id=identity, canvas=canvas, by=by, base_revision=base, summary=summary, estimate_s=estimate,
                    parent=parent, created_at=created, updated_at=updated, items=shown,
                    state=_state(items, created, self.clock() if now is None else now))

    def _row(self, canvas, identity):
        row = self.db.execute('SELECT * FROM assist_proposals WHERE canvas = ? AND id = ?', (canvas, identity)).fetchone()
        if row is None:
            raise CanvasError('not_found', 'The proposal does not exist.')
        return row

    def get(self, canvas, identity):
        with self.lock:
            return self._view(self._row(canvas, identity))

    def list(self, canvas, *, open_only=False):
        with self.lock:
            rows = self.db.execute('SELECT * FROM assist_proposals WHERE canvas = ? ORDER BY created_at DESC, id', (canvas,)).fetchall()
        views = [self._view(row) for row in rows]
        return [v for v in views if v['state'] in ('asked', 'partly')] if open_only else views

    # Submit -----------------------------------------------------------------------------------------------
    def submit(self, canvas, base_revision, key, items, *, by=None, summary=None, estimate_s=None, parent=None):
        """Store a proposal made against `base_revision`, which must be the canvas's current revision."""
        key = _key(key)
        summary = _text(summary, '/summary', MAX_SUMMARY)
        if estimate_s is not None and (isinstance(estimate_s, bool) or not isinstance(estimate_s, (int, float))
                                       or not 0 <= estimate_s <= 30 * 86400):
            raise _invalid('/estimate_s', 'the estimated seconds of the runs, or null')
        if isinstance(base_revision, bool) or not isinstance(base_revision, int):
            raise _invalid('/base_revision', 'the revision the proposal was made against')
        digest = _digest(dict(base=base_revision, items=items, summary=summary, parent=parent,
                                           estimate=estimate_s))
        with self.lock:
            row = self.db.execute('SELECT id, digest FROM assist_proposals WHERE canvas = ? AND key = ?', (canvas, key)).fetchone()
            if row is not None:
                if row[1] != digest:
                    raise CanvasError('idempotency_conflict', 'This key was already used for a different proposal.')
                return self._view(self._row(canvas, row[0]))
            items = _items(items)
            found = self.store.get(canvas)
            if found['revision'] != base_revision:
                raise CanvasError('stale_revision', 'The canvas changed since the proposal was made.',
                                  revision=found['revision'])
            if parent is not None:
                self._row(canvas, parent)
            now = self.clock()
            for item, tried in zip(items, dry_run(found['document'], items, now, by)):
                item.update(tried)
            identity = 'p' + secrets.token_hex(6)
            self.db.execute('INSERT INTO assist_proposals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                            (canvas, identity, key, digest, by, base_revision, summary, estimate_s, parent, now, now,
                             _dumps(items)))
            if parent is not None:
                # A proposal the user edited replaces the one it came from: what is still open there is declined.
                self._decline_open(canvas, parent, now)
            return self._view(self._row(canvas, identity), now)

    def _decline_open(self, canvas, identity, now):
        row = self._row(canvas, identity)
        items = json.loads(row[-1])
        for item in items:
            if item['state'] in ('pending', 'conflict'):
                item['state'] = 'declined'
        self._save(canvas, identity, items, now)

    def _save(self, canvas, identity, items, now):
        self.db.execute('UPDATE assist_proposals SET items = ?, updated_at = ? WHERE canvas = ? AND id = ?',
                        (_dumps(items), now, canvas, identity))

    # Decisions --------------------------------------------------------------------------------------------
    def _chosen(self, items, which, path='/items'):
        if which == 'all':
            return [item['n'] for item in items]
        if not isinstance(which, list) or not which or any(isinstance(n, bool) or not isinstance(n, int) for n in which):
            raise _invalid(path, 'the numbers of the items, or "all"')
        known = {item['n'] for item in items}
        for n in which:
            if n not in known:
                raise _invalid(path, f'item numbers from 1 to {len(items)}')
        return sorted(set(which))

    def _stepped(self, canvas, key, asked, work):
        """Run a decision once per key: the same key sent again with the same request returns the first answer; the
        same key with a different request (other items) is refused, never answered with the first one."""
        digest = _digest(asked)
        row = self.db.execute('SELECT digest, result FROM assist_steps WHERE canvas = ? AND key = ?', (canvas, key)).fetchone()
        if row is not None:
            if row[0] != digest:
                raise CanvasError('idempotency_conflict', 'This key was already used for a different decision.')
            return dict(json.loads(row[1]), replayed=True)
        result = work()
        now = self.clock()
        self.db.execute('INSERT INTO assist_steps VALUES (?, ?, ?, ?, ?)', (canvas, key, digest, _dumps(result), now))
        self.db.execute('DELETE FROM assist_steps WHERE at < ?', (now - STEPS_KEEP,))
        return dict(result, replayed=False)

    def _who_changed(self, canvas, since, keys):
        """{(area, id): {by, revision}} of the latest change after `since` to each key, when the log still has it."""
        try:
            found = self.store.since(canvas, since)
        except CanvasError:
            return {}
        if found.get('type') != 'changes':
            return {}
        who = {}
        for change in found['changes']:
            for patch in change['patches']:
                if _area_key(patch) in keys:
                    who[_area_key(patch)] = dict(by=change['by'], revision=change['revision'])
        return who

    def _conflict(self, canvas, item, document, expected, since):
        differ = differences(document, expected)
        who = self._who_changed(canvas, since, {(d['area'], d['id']) for d in differ})
        for entry in differ:
            entry.update(who.get((entry['area'], entry['id']), {}))
        return differ

    def accept(self, canvas, identity, which, key, *, by=None, published=None):
        """Apply the chosen items, each as its own change on the current revision.

        Returns {proposal, applied: [{n, revision, patches}], conflicts: [{n, reason, ...}], runs: [{n, cards, scope}]}.
        `published(result, operations)` is called after each change commits, to tell the open pages."""
        key = _key(key)

        def work():
            row = self._row(canvas, identity)
            items = json.loads(row[-1])
            view = self._view(row)
            if view['state'] == 'expired':
                raise CanvasError('invalid', 'The proposal expired; ask for a new one.', path='/proposal')
            chosen = self._chosen(items, which)
            by_number = {item['n']: item for item in items}
            applied, conflicts, runs = [], [], []
            for n in chosen:
                item = by_number[n]
                if item['state'] in ('applied', 'declined', 'reverted'):
                    continue  # decided already; an applied item's run is not started twice
                missing = [m for m in item['needs'] if by_number[m]['state'] != 'applied']
                if missing:
                    item.update(state='conflict', conflict=dict(reason='needs', items=missing))
                    conflicts.append(dict(n=n, reason='needs', items=missing))
                    continue
                if item['ops']:
                    with canvas_prompts.words_of(row[4]):       # accepted by the person, written by who suggested it
                        outcome = self._apply_item(canvas, item, f'{identity}.{key}', by, published, row[5])
                    if outcome.get('conflict'):
                        item.update(state='conflict', conflict=outcome['conflict'])
                        conflicts.append(dict(n=n, **outcome['conflict']))
                        continue
                    item['revision'] = outcome['revision']
                    applied.append(dict(n=n, revision=outcome['revision'], patches=outcome['patches']))
                item['state'] = 'applied'
                item.pop('conflict', None)
                if item.get('run'):
                    runs.append(dict(n=n, **item['run']))
            now = self.clock()
            self._save(canvas, identity, items, now)
            return dict(proposal=self._view(self._row(canvas, identity), now), applied=applied, conflicts=conflicts,
                        runs=runs)

        with self.lock:
            return self._stepped(canvas, f'accept:{identity}:{key}', dict(which=which), work)

    def _apply_item(self, canvas, item, key, by, published, base_revision):
        for _attempt in range(MAX_RETRIES):
            found = self.store.get(canvas)
            document, revision = found['document'], found['revision']
            if not _matches(document, item['before']):
                if _matches(document, item['after']):
                    # Already there (a previous answer to this same request was lost): nothing to apply.
                    return dict(revision=revision, patches=[])
                return dict(conflict=dict(reason='changed', changed=self._conflict(canvas, item, document,
                                                                                    item['before'], base_revision)))
            try:
                result = self.write(canvas, revision, f'{key}.{item["n"]}', item['ops'], by=by)
            except CanvasError as error:
                if error.code == 'stale_revision':
                    continue  # someone committed between the read and the write: check again on the new state
                if error.code in ('invalid', 'link_refused'):
                    return dict(conflict=_refused(error))
                raise
            if published is not None and not result.get('replayed'):
                published(result, item['ops'])
            return dict(revision=result['revision'], patches=result['patches'])
        return dict(conflict=dict(reason='busy', message='The canvas kept changing; try again.'))

    def revert(self, canvas, identity, which, key, *, by=None, published=None):
        """Take back applied items, newest first, when what each one left is still there."""
        key = _key(key)

        def work():
            row = self._row(canvas, identity)
            items = json.loads(row[-1])
            chosen = self._chosen(items, which)
            by_number = {item['n']: item for item in items}
            reverted, conflicts = [], []
            for n in sorted(chosen, reverse=True):
                item = by_number[n]
                if item['state'] != 'applied':
                    continue
                # Newest first: a dependent item chosen with this one was reverted just before, unless it conflicted
                # and is still applied, in which case taking this one back would take the user's change with it.
                needed_by = [m['n'] for m in items if n in m['needs'] and m['state'] == 'applied']
                if needed_by:
                    conflicts.append(dict(n=n, reason='needed_by', items=needed_by))
                    continue
                if not item['ops']:
                    item['state'] = 'reverted'
                    reverted.append(dict(n=n, revision=None))
                    continue
                outcome = self._revert_item(canvas, item, f'{identity}.{key}', by, published)
                if outcome.get('conflict'):
                    conflicts.append(dict(n=n, **outcome['conflict']))
                    continue
                item['state'] = 'reverted'
                reverted.append(dict(n=n, revision=outcome['revision']))
            now = self.clock()
            self._save(canvas, identity, items, now)
            return dict(proposal=self._view(self._row(canvas, identity), now), reverted=reverted, conflicts=conflicts)

        with self.lock:
            return self._stepped(canvas, f'revert:{identity}:{key}', dict(which=which), work)

    def _revert_item(self, canvas, item, key, by, published):
        for _attempt in range(MAX_RETRIES):
            found = self.store.get(canvas)
            document, revision = found['document'], found['revision']
            if _matches(document, item['before']):
                return dict(revision=revision)
            if not _matches(document, item['after']):
                return dict(conflict=dict(reason='changed', changed=self._conflict(canvas, item, document, item['after'],
                                                                                    item.get('revision', 0))))
            operations = patches_to_operations(document, item['before'])
            if not operations:
                return dict(revision=revision)
            try:
                result = self.write(canvas, revision, f'{key}.r{item["n"]}', operations, by=by)
            except CanvasError as error:
                if error.code == 'stale_revision':
                    continue
                if error.code in ('invalid', 'link_refused'):
                    return dict(conflict=_refused(error))
                raise
            if published is not None and not result.get('replayed'):
                published(result, operations)
            return dict(revision=result['revision'])
        return dict(conflict=dict(reason='busy', message='The canvas kept changing; try again.'))

    # "Keep this version" after a cast card changed ------------------------------------------------------------
    def keep(self, canvas, card, version, revisions):
        """The user keeps a shot's version although cast cards it used changed: {cast_id: revision} seen then.

        The question comes back only when one of those cast cards changes again."""
        _revisions(revisions)
        for path, value in (('/card', card), ('/version', version)):
            if not isinstance(value, str) or not ID.match(value):
                raise _invalid(path, 'an id of 1-64 letters, digits, - or _')
        with self.lock:
            self.db.execute('INSERT OR REPLACE INTO assist_cast_kept VALUES (?, ?, ?, ?, ?)',
                            (canvas, card, version, _dumps(revisions), self.clock()))

    def kept(self, canvas):
        """{(card, version): {cast_id: revision}} the user answered "keep" for."""
        with self.lock:
            rows = self.db.execute('SELECT card, version, revisions FROM assist_cast_kept WHERE canvas = ?', (canvas,)).fetchall()
        return {(r[0], r[1]): json.loads(r[2]) for r in rows}

    # The time budget an assistant spends on its own ------------------------------------------------------------
    def record_spent(self, canvas, key, revision, seconds, *, by=None):
        """An assistant went ahead on its own (no proposal) with a step estimated at `seconds`, leaving the canvas at
        `revision`. The estimate counts until settle() puts the step's actual time in its place. `key` names the step
        (its idempotency key); recording it again changes nothing. What the user accepted is not recorded here."""
        _key(key)
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            raise _invalid('/revision', 'the canvas revision the step left')
        _seconds(seconds)
        with self.lock:
            self.db.execute('INSERT OR IGNORE INTO assist_spent VALUES (?, ?, ?, ?, 0, ?, ?)',
                            (canvas, key, revision, float(seconds), by, self.clock()))

    def settle(self, canvas, key, seconds):
        """The step's runs are over: its actual seconds replace its estimate (an estimate that was low then does not
        let the assistant run past the budget). Returns False for a step not recorded."""
        _key(key)
        _seconds(seconds)
        with self.lock:
            done = self.db.execute('UPDATE assist_spent SET seconds = ?, settled = 1 WHERE canvas = ? AND key = ?',
                                   (float(seconds), canvas, key))
        return done.rowcount > 0

    def spent(self, canvas, since_revision):
        """Seconds assistants used on their own after `since_revision` (the autonomy setting's last change: a new
        setting starts a new budget): actual time for finished steps, the estimate for the others."""
        with self.lock:
            row = self.db.execute('SELECT COALESCE(SUM(seconds), 0) FROM assist_spent WHERE canvas = ? AND revision > ?',
                                  (canvas, since_revision)).fetchone()
        return float(row[0])

    # Which cast cards a version was made with -------------------------------------------------------------------
    def record_cast(self, canvas, card, version, revisions):
        """Remember the cast card revisions a version is being made with ({cast_id: revision}, possibly empty).

        Called when a run gives a card its new version. The version's ref later changes from the job to the saved
        work; this record does not, so "Character updated" still works for a finished shot."""
        _revisions(revisions, allow_empty=True)
        for path, value in (('/card', card), ('/version', version)):
            if not isinstance(value, str) or not ID.match(value):
                raise _invalid(path, 'an id of 1-64 letters, digits, - or _')
        with self.lock:
            self.db.execute('INSERT OR REPLACE INTO assist_version_cast VALUES (?, ?, ?, ?, ?)',
                            (canvas, card, version, _dumps(revisions), self.clock()))

    def cast_changes(self, canvas, document, current):
        """{(card, version): [{cast, title, from, to, at}]} for shot cards whose current version used a cast card
        changed since, leaving out what the user kept. current: the cast library now, {id: {revision, title,
        updated_at}}. A removed cast card is not "updated"."""
        cards = document.get('cards') or {}
        cards = cards.values() if isinstance(cards, dict) else cards
        wanted = {(c['id'], c.get('current')) for c in cards if c.get('type') == 'shot' and c.get('current')}
        if not wanted:
            return {}
        with self.lock:
            rows = self.db.execute('SELECT card, version, revisions FROM assist_version_cast WHERE canvas = ?', (canvas,)).fetchall()
            kept = self.kept(canvas)
        found = {}
        for card, version, text in rows:
            if (card, version) not in wanted:
                continue
            answered = kept.get((card, version), {})
            changed = [dict(row, title=(current.get(row['cast']) or {}).get('title'))
                       for row in cast_updated(json.loads(text), current)
                       if not (isinstance(answered.get(row['cast']), int) and answered[row['cast']] >= row['to'])]
            if changed:
                found[(card, version)] = changed
        return found

    def prune(self, canvas, document):
        """Forget the cast records and "keep" answers of versions the canvas no longer has anywhere: not on a card, not
        in recently removed cards or versions (those can still come back). Returns how many rows went."""
        held = set()
        for card in (document.get('cards') or {}).values():
            held.update((card['id'], v['id']) for v in card.get('versions', ()))
        for identity, kept in (document.get('trash') or {}).items():
            held.update((identity, v['id']) for v in (kept.get('card') or {}).get('versions', ()))
        for kept in (document.get('trash_versions') or {}).values():
            if isinstance(kept, dict) and isinstance(kept.get('card'), str) and isinstance((kept.get('version') or {}).get('id'), str):
                held.add((kept['card'], kept['version']['id']))
        gone = 0
        with self.lock:
            for table in ('assist_version_cast', 'assist_cast_kept'):
                rows = self.db.execute(f'SELECT card, version FROM {table} WHERE canvas = ?', (canvas,)).fetchall()
                for card, version in rows:
                    if (card, version) not in held:
                        self.db.execute(f'DELETE FROM {table} WHERE canvas = ? AND card = ? AND version = ?', (canvas, card, version))
                        gone += 1
        return gone

    def is_kept(self, canvas, card, version, cast, revision):
        """True when the user kept this version with `cast` already at `revision` (or later): the object view leaves
        that cast card out of the version's cast_updated."""
        with self.lock:
            row = self.db.execute('SELECT revisions FROM assist_cast_kept WHERE canvas = ? AND card = ? AND version = ?',
                                  (canvas, card, version)).fetchone()
        if row is None:
            return False
        seen = json.loads(row[0]).get(cast)
        return isinstance(seen, int) and not isinstance(revision, bool) and isinstance(revision, int) and seen >= revision

    def decline(self, canvas, identity, which):
        with self.lock:
            row = self._row(canvas, identity)
            items = json.loads(row[-1])
            chosen = set(self._chosen(items, which))
            for item in items:
                if item['n'] in chosen and item['state'] in ('pending', 'conflict'):
                    item['state'] = 'declined'
            now = self.clock()
            self._save(canvas, identity, items, now)
            return self._view(self._row(canvas, identity), now)


# How far the assistant goes on its own ------------------------------------------------------------------------
def autonomy(value):
    """{level, budget_s} from a stored setting: finish when none was set; one this version does not know asks first."""
    if value is None:
        return dict(level='finish', budget_s=None)
    if not isinstance(value, dict) or value.get('level') not in AUTONOMY:
        return dict(level='ask_each', budget_s=None)
    budget = value.get('budget_s')
    if value['level'] == 'budget':
        if isinstance(budget, bool) or not isinstance(budget, (int, float)) or not 0 < budget <= BUDGET_MAX:
            return dict(level='ask_before_run', budget_s=None)
        return dict(level='budget', budget_s=float(budget))
    return dict(level=value['level'], budget_s=None)


def decide(setting, *, changes, run_estimate_s=None, spent_s=0.0):
    """'apply' when the assistant may go ahead, 'propose' when it must ask.

    changes: the step edits the canvas. run_estimate_s: the planned seconds of the runs in the step (None: no run;
    an unknown estimate for a run is passed as float('inf')). spent_s: estimated seconds already used from the budget."""
    setting = autonomy(setting)
    runs = run_estimate_s is not None
    if setting['level'] == 'finish':
        return 'apply'
    if setting['level'] == 'ask_each':
        return 'propose' if changes or runs else 'apply'
    if not runs:
        return 'apply'
    if setting['level'] == 'ask_before_run':
        return 'propose'
    left = setting['budget_s'] - max(0.0, spent_s)
    return 'apply' if run_estimate_s <= left else 'propose'


# "Assistant is editing" ---------------------------------------------------------------------------------------
class Presence:
    """Short-lived marks of who is editing which card. Not part of the document or its revision."""

    def __init__(self, clock=time.time):
        self.clock, self.marks, self.lock = clock, {}, threading.Lock()

    def mark(self, canvas, by, cards, ttl_s):
        if not isinstance(by, str) or not by or len(by) > 80:
            raise _invalid('/by', 'who is editing, up to 80 characters')
        if not isinstance(cards, list) or len(cards) > 256 or any(not isinstance(c, str) or not ID.match(c) for c in cards):
            raise _invalid('/cards', 'up to 256 card ids')
        if isinstance(ttl_s, bool) or not isinstance(ttl_s, (int, float)) or not 0 <= ttl_s <= PRESENCE_MAX_TTL:
            raise _invalid('/ttl_s', f'seconds from 0 to {PRESENCE_MAX_TTL:g}; 0 clears')
        until = self.clock() + ttl_s
        with self.lock:
            marks = self.marks.setdefault(canvas, {})
            for key in [k for k in marks if k[1] == by]:
                del marks[key]
            if ttl_s > 0:
                for card in cards:
                    marks[(card, by)] = until
        return self.editing(canvas)

    def editing(self, canvas):
        now = self.clock()
        with self.lock:
            marks = self.marks.get(canvas, {})
            for key in [k for k, until in marks.items() if until <= now]:
                del marks[key]
            return [dict(card=card, by=by, until=until) for (card, by), until in sorted(marks.items())]


# Waiting on the user ------------------------------------------------------------------------------------------
def waiting(document, objects, proposals, kept=None, changes=None):
    """What waits on the user, newest first: open proposals, failed runs, shots whose cast changed.

    document: the canvas document; objects: {ref: view} with `state` and, for versions, `cast_updated`;
    proposals: the canvas's proposal views; kept: Proposals.kept(), the versions the user kept, with the cast
    revisions seen then (a later change to the same cast card asks again); changes: Proposals.cast_changes(), which
    knows a finished version's cast too (its ref is then the saved work, whose view has no cast_updated)."""
    rows = []
    for proposal in proposals:
        if proposal['state'] in ('asked', 'partly'):
            open_items = [item['n'] for item in proposal['items'] if item['state'] in ('pending', 'conflict')]
            rows.append(dict(kind='proposal', proposal=proposal['id'], items=open_items,
                             conflicts=[i['n'] for i in proposal['items'] if i['state'] == 'conflict'],
                             at=proposal['updated_at']))
    cards = document['cards'].values() if isinstance(document.get('cards'), dict) else document.get('cards', [])
    for card in cards:
        current = next((v for v in card.get('versions', []) if v['id'] == card.get('current')), None)
        latest = card['versions'][-1] if card.get('versions') else None
        if latest is not None:
            view = objects.get(latest['ref']) or {}
            if view.get('state') == 'failed':
                rows.append(dict(kind='failed', card=card['id'], version=latest['id'], error=view.get('error'),
                                 at=view.get('created_at')))
        if current is not None and card['type'] == 'shot':
            view = objects.get(current['ref']) or {}
            updated = (changes or {}).get((card['id'], current['id'])) or view.get('cast_updated')
            answered = kept.get((card['id'], current['id'])) if isinstance(kept, dict) else None
            if updated and answered is not None:
                updated = [u for u in updated if answered.get(u['cast'], -1) < u['to']]
            if updated:
                rows.append(dict(kind='cast_updated', card=card['id'], version=current['id'], cast=updated,
                                 at=max((u.get('at') or 0) for u in updated) or None))
    rows.sort(key=lambda r: r.get('at') or 0, reverse=True)
    return rows


# Cast changed since a version was made -------------------------------------------------------------------------
def cast_updated(used, current):
    """[{cast, from, to, at}] for each cast card a version used whose revision has gone up since.

    used: {cast_id: revision} recorded when the version was submitted; current: {cast_id: {revision, updated_at}}.
    A removed cast card is not "updated": the version keeps what it was made with."""
    rows = []
    for identity, revision in sorted((used or {}).items()):
        now = current.get(identity)
        if not isinstance(now, dict) or isinstance(revision, bool) or not isinstance(revision, int):
            continue
        if isinstance(now.get('revision'), int) and now['revision'] > revision:
            rows.append({'cast': identity, 'from': revision, 'to': now['revision'], 'at': now.get('updated_at')})
    return rows


# A clip in the editor that came from a card ---------------------------------------------------------------------
def clip_update(card_id, source, document):
    """{card, version, ref} when the card an editor clip came from now shows another version, else None.

    The clip keeps the card's id (clip.ref) and its source (work:<id>), the same ref the card's version holds, so no
    other field is needed and an older FreeVideo that saves the project keeps both. Replacing the clip's source
    (keeping its in point and length on the timeline) is the editor's own rule code, not done here."""
    cards = document.get('cards')
    card = cards.get(card_id) if isinstance(cards, dict) and isinstance(card_id, str) else None
    if card is None or not card.get('current') or not isinstance(source, str):
        return None
    current = next((v for v in card.get('versions', ()) if v.get('id') == card['current']), None)
    if current is None or current.get('ref') == source:
        return None
    if not any(v.get('ref') == source for v in card.get('versions', ())):
        return None  # the clip does not show one of this card's versions: not "a newer version of the same card"
    return dict(card=card_id, version=current['id'], ref=current['ref'])
