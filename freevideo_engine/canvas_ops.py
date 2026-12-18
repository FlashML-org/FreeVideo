"""One set of canvas operations for every writer that is not the page's own pointer: the assistant and agents.

Reading cards, adding a card, linking, changing fields, running cards and reading results all go through CanvasOps,
which changes a canvas only through the store's operations (canvas_store) and tells the open pages through the one
place that does so (Canvases.committed). Every read answers with the revision it saw; every write names the revision
it was based on. When the canvas changed in between, the write is refused with the current revision and a list of
who changed which cards since: the later writer reads those again and redoes its change. Nothing is rebased or
overwritten on its behalf.

The convenience writes (add a card without saying where, link without an order) are worked out against the document
at the caller's revision and sent as ordinary operations, so the page, the log and undo see nothing special. Ids they
make up come from the idempotency key, so the same request sent again is the same change.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
import time

from . import canvas_store
from .canvas_box import card_box, card_size
from .canvas_store import CanvasError

GAP = 40
READ_LIMIT = 200
READ_DEFAULT = 50
WAIT_MOST = 25.0
PRESENCE_SECONDS = 10.0
RUN_SCOPES = ('card', 'segment', 'downstream')
DIGEST = 16                         # hex digits of a request's digest in the store key of a worked-out write
RUN_ATTEMPTS = 3                    # an accepted run retried on a newer revision when someone wrote in between
FINISHED = ('done', 'failed', 'cancelled', 'missing')   # object states after which a job uses no more time
CAST_LIMIT = 10000
log = logging.getLogger(__name__)
# Where a refused run is wrong and what it takes, by the run layer's stable codes. The run layer's own sentences can
# carry a request's text, so they are not passed on; plan names each card's problems.
RUN_PATHS = {'invalid_scope': '/scope', 'invalid_cards': '/cards', 'invalid_request': '/cards', 'nothing_to_run': '/cards'}
RUN_RULES = {'invalid_scope': 'one of card, segment, downstream',
             'invalid_cards': 'a list of card ids, or segment ids with scope segment',
             'invalid_request': 'cards whose settings and links make a valid request; plan names the problem of each card',
             'nothing_to_run': 'at least one card that runs; plan says why each was skipped'}
# What a brief card keeps: enough to choose which cards to read in full.
BRIEF = ('id', 'type', 'title', 'rect', 'locked', 'current', 'ref')
# What a version's row takes from the view of the job or work it points at (the page's contract names them).
RESULT_FIELDS = ('state', 'kind', 'title', 'video', 'poster', 'image', 'width', 'height', 'seconds', 'fps', 'fraction',
                 'eta_s', 'queue_position', 'step', 'steps', 'favorite', 'work', 'error_code', 'error', 'resumable',
                 'created_at')


def _invalid(path, message):
    return CanvasError('invalid', message, path=path)


def made_id(prefix, key, *parts):
    """An id that follows from the idempotency key, so a request sent again names the same card or link."""
    text = '\n'.join([key, *map(str, parts)])
    return prefix + hashlib.sha256(text.encode('utf-8')).hexdigest()[:14]


def touched(patches):
    """{cards, links, segments, settings} a change replaced, from the store's patches: the ids of cards (added,
    changed or removed) and links, and whether the segments or the canvas's own settings changed."""
    cards, links, segments, settings = [], [], False, False
    for patch in patches:
        area = patch['area']
        if area in ('cards', 'trash'):
            if patch['id'] not in cards:
                cards.append(patch['id'])
        elif area == 'links':
            links.append(patch['id'])
        elif area == 'segments':
            segments = True
        elif area == 'settings':
            settings = True
        # A removed version waiting to be restored changes its card as well, which is already listed.
    return dict(cards=cards, links=links, segments=segments, settings=settings)


def renamed(error, table):
    """`error` with its path said in the caller's own fields: `table` maps a prefix of the store's operation path
    (such as /operations/0/card) to the field the caller wrote (such as /card). Longest prefix first."""
    path = getattr(error, 'path', None)
    if isinstance(path, str):
        for prefix, field in sorted(table.items(), key=lambda item: -len(item[0])):
            if path == prefix or path.startswith(prefix + '/'):
                error.path = field + path[len(prefix):]
                break
    return error


def overlaps(a, b, gap=0):
    return (a['x'] < b['x'] + b['w'] + gap and b['x'] < a['x'] + a['w'] + gap
            and a['y'] < b['y'] + b['h'] + gap and b['y'] < a['y'] + a['h'] + gap)


def free_place(document, size, anchor=None):
    """A rectangle of `size` that covers no card: right of `anchor` (a card id) when given, else right of the
    newest card, moving down the column until it is clear. Cards are where the page draws them (canvas_box), whatever
    width and height they store."""
    cards = document['cards']
    rects = [card_box(card) for card in cards.values()]
    if not rects:
        return dict(x=0, y=0, **size)
    base = card_box(cards[anchor]) if anchor in cards else rects[-1]
    place = dict(x=base['x'] + base['w'] + GAP, y=base['y'], **size)
    # Each step moves below at least one more rectangle, so the walk ends within len(rects) steps.
    for _ in range(len(rects) + 1):
        hit = [r for r in rects if overlaps(place, r, GAP - 1)]
        if not hit:
            break
        place['y'] = max(r['y'] + r['h'] for r in hit) + GAP
    return place


def shared(canvases):
    """The one CanvasOps of a server's canvases: the assistant's routes and the Agent's routes use the same one, so
    a wait hears every change and presence is kept in one place."""
    found = getattr(canvases, 'ops', None)
    if found is None:
        from . import canvas_proposals
        found = canvases.ops = CanvasOps(canvases, presence=canvas_proposals.Presence())
    return found


class CanvasOps:
    """The operations on canvases. `canvases` is canvas_routes.Canvases (its store, its publish, its object views and,
    once the run layer is there, its runner). Methods are plain calls that may wait on the store; wait() is the one
    coroutine and runs on the server's loop."""

    def __init__(self, canvases, *, presence=None, runner=None, proposals=None, cast=None, clock=time.monotonic):
        self.canvases, self.store = canvases, canvases.store
        self.presence, self._runner, self.clock = presence, runner, clock
        # The assistant's proposals (canvas_proposals.Proposals), made on first use so that their items are written
        # through change() like every other write. `cast` returns the cast library now ({id: {revision, title,
        # updated_at}}); by default it is read through the run layer's Jobs.
        self._proposals, self._cast, self._hooked = proposals, cast, None
        self._waiters = {}
        self._shown_waiting, self._refreshing = {}, set()
        # Steps an assistant applied on its own whose runs are not over yet: (canvas, key) -> {jobs, started}.
        # Kept in memory: after a restart such a step keeps counting its estimate.
        self._steps = {}
        # One step at a time per canvas from reading the budget to recording what it took: two steps sent at once
        # cannot both fit in the same remaining time.
        self._budget_locks = {}
        self._lock = threading.RLock()
        canvases.listeners.append(self._heard)

    # Reads ------------------------------------------------------------------------------------------------
    def list(self, project=None):
        """The canvases in the list: those in Recently deleted are not here, and the page's cover is not (an agent reads
        the cards)."""
        return dict(canvases=[{key: value for key, value in row.items() if key != 'cover'} for row in self.store.list(project)])

    def create(self, *, title=None, project=None, episode=None):
        return self.store.create(title=title, project=project, episode=episode)

    def document(self, canvas):
        """{revision, document, title, project, episode}: the stored document, cards and links by id."""
        return self.store.get(canvas)

    def changed_since(self, canvas, revision):
        """[{revision, by, kind, cards, links, segments}] for each change after `revision`, oldest first; None when
        the log no longer reaches back that far (read the canvas again)."""
        state = self.store.since(canvas, revision)
        if state['type'] != 'changes':
            return None
        return [dict(revision=row['revision'], by=row['by'], kind=row['kind'], **touched(row['patches']))
                for row in state['changes']]

    def read(self, canvas, *, cards=None, types=None, segment=None, region=None, after=None, limit=READ_DEFAULT,
             detail='full'):
        """One page of a canvas: its revision, counts, and the cards asked for with the links that touch them and
        the views of the objects they point at. Cards come in the order they were added; `next` continues."""
        found = self.store.get(canvas)
        document = found['document']
        limit = max(0, min(READ_LIMIT, int(limit)))
        chosen = list(document['cards'].values())
        if cards is not None:
            missing = [identity for identity in cards if identity not in document['cards']]
            if missing:
                raise _invalid('/cards', 'cards on this canvas; not found: ' + ', '.join(missing[:8]))
            wanted = set(cards)
            chosen = [card for card in chosen if card['id'] in wanted]
        if types is not None:
            chosen = [card for card in chosen if card['type'] in types]
        if segment is not None:
            members = next((s['cards'] for s in document['segments'] if s['id'] == segment), None)
            if members is None:
                raise _invalid('/segment', 'a segment on this canvas')
            order = {identity: index for index, identity in enumerate(members)}
            chosen = sorted((card for card in chosen if card['id'] in order), key=lambda card: order[card['id']])
        if region is not None:
            chosen = [card for card in chosen if overlaps(card['rect'], region)]
        if after is not None:
            position = next((index for index, card in enumerate(chosen) if card['id'] == after), None)
            if position is None:
                raise _invalid('/after', 'the `next` value of the page before this one')
            chosen = chosen[position + 1:]
        page, more = chosen[:limit], len(chosen) > limit
        ids = {card['id'] for card in page}
        links = [link for link in document['links'].values() if link['from']['card'] in ids or link['to']['card'] in ids]
        types_count = {}
        for card in document['cards'].values():
            types_count[card['type']] = types_count.get(card['type'], 0) + 1
        shown = [self._card(card, detail) for card in page]
        return dict(id=found['id'], title=found['title'], project=found['project'], episode=found['episode'],
                    revision=found['revision'],
                    counts=dict(cards=len(document['cards']), links=len(document['links']),
                                segments=len(document['segments']), removed=len(document['trash']), types=types_count),
                    cards=shown, links=links, segments=document['segments'],
                    objects=self._views(page), next=page[-1]['id'] if more and page else None)

    def _card(self, card, detail):
        if detail != 'brief':
            return card
        brief = {name: card[name] for name in BRIEF if name in card}
        brief['versions'] = len(card.get('versions') or ())
        return brief

    def _views(self, cards):
        refs = set()
        for card in cards:
            if card.get('ref'):
                refs.add(card['ref'])
            refs.update(version['ref'] for version in card.get('versions') or () if version.get('ref'))
        if not refs:
            return {}
        try:
            return self.canvases.resolve(refs) or {}
        except Exception:
            # The cards are still worth reading when the object layer cannot answer; states are simply absent.
            return {}

    def results(self, canvas, cards=None):
        """What each card has made: its versions, newest last, each with the state and files of the job or work it
        points at, and which one is current."""
        found = self.store.get(canvas)
        document = found['document']
        if cards is not None:
            missing = [identity for identity in cards if identity not in document['cards']]
            if missing:
                raise _invalid('/cards', 'cards on this canvas; not found: ' + ', '.join(missing[:8]))
            chosen = [document['cards'][identity] for identity in dict.fromkeys(cards)]
        else:
            chosen = [card for card in document['cards'].values() if card.get('versions')]
        views = self._views(chosen)
        rows = []
        for card in chosen:
            versions = [dict(id=version['id'], ref=version.get('ref'), current=version['id'] == card.get('current'),
                             **({'flag': version['flag']} if version.get('flag') else {}),
                             **self._result(views.get(version.get('ref')))) for version in card.get('versions') or ()]
            rows.append(dict(card=card['id'], type=card['type'], title=card.get('title'), current=card.get('current'),
                             locked=card.get('locked', False), versions=versions))
        return dict(id=found['id'], revision=found['revision'], results=rows)

    @staticmethod
    def _result(view):
        if not isinstance(view, dict):
            return dict(state='unknown')
        return {name: view[name] for name in RESULT_FIELDS if name in view}

    # Writes -----------------------------------------------------------------------------------------------
    def change(self, canvas, base_revision, key, operations, *, by):
        """Apply `operations` to `base_revision`, all or none, and tell the open pages.

        Returns {revision, applied, replayed, patches}. A canvas that changed since `base_revision` raises
        CanvasError('stale_revision') with the current revision and, as `.changed`, who changed what since."""
        try:
            result = self.store.apply(canvas, base_revision, key, operations, by=by)
        except CanvasError as error:
            raise self._with_changes(error, canvas, base_revision) from None
        answer = self.canvases.committed(canvas, result, 'change', operations)
        if not answer['replayed']:
            self._mark(canvas, by, touched(result['patches'])['cards'])
        return answer

    def _with_changes(self, error, canvas, base_revision):
        if error.code == 'stale_revision' and isinstance(base_revision, int) and not isinstance(base_revision, bool):
            try:
                error.changed = self.changed_since(canvas, base_revision)
            except CanvasError:
                error.changed = None
        return error

    def _mark(self, canvas, by, cards):
        """Cards an assistant or an agent just changed show who is editing them for a few seconds; a person's own
        changes do not."""
        if self.presence is None or not cards or not isinstance(by, str) or by == 'page':
            return
        try:
            # The change is already committed: a mark that cannot be made never turns it into an error.
            editing = self.presence.mark(canvas, by[:80], list(cards)[:256], PRESENCE_SECONDS)
        except (CanvasError, ValueError, TypeError):
            log.warning('[FreeVideo] Canvas editing mark not made', exc_info=True)
            return
        self.canvases.publish(canvas, dict(type='presence', editing=editing))

    def _request_key(self, key, base_revision, request):
        """The store key of a write whose operations are worked out here: the caller's key and a digest of what was
        asked, not of the revision it was asked at.

        The same request sent again, at any revision, has the same store key and finds its first answer; the same key
        with other content has another, which the log shows as a clash. Ids made up for the write come from it too."""
        if not isinstance(key, str) or not canvas_store.KEY.match(key) or len(key) > 100:
            raise _invalid('/key', 'an idempotency key of 1-100 letters, digits, ., :, - or _')
        if isinstance(base_revision, bool) or not isinstance(base_revision, int):
            raise _invalid('/base_revision', 'the revision the change was based on')
        text = json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=str)
        return key + '.' + hashlib.sha256(text.encode('utf-8')).hexdigest()[:DIGEST]

    def _keyed(self, canvas, prefix):
        """The changes still in the canvas's log whose key starts with `prefix`, whatever revision they were made at.
        Uses the store's own lookup when it has one; otherwise reads the whole kept log."""
        finder = getattr(self.store, 'keyed', None)
        if finder is not None:
            return finder(canvas, prefix)
        revision = self.store.get(canvas)['revision']
        for _attempt in range(3):
            state = self.store.since(canvas, max(0, revision - canvas_store.KEEP_OPERATIONS))
            if state['type'] == 'changes':
                return [row for row in state['changes'] if isinstance(row.get('key'), str) and row['key'].startswith(prefix)]
            revision = state['revision']       # the canvas moved on while reading: read from its newer end
        return []

    def _worked_out(self, canvas, base_revision, stored, by, build):
        """Apply `build(document)`'s operations at `base_revision` under the store key `stored` (_request_key).

        The same request already made, at any revision, gets its first answer back; the same key with other content
        is a clash. Otherwise the operations are worked out against the caller's revision only: a canvas that has
        moved on is refused as stale, as an explicit change would be."""
        caller = stored[:-DIGEST]
        for row in self._keyed(canvas, caller):
            if row['key'] == stored:
                return dict(revision=row['revision'], applied=True, replayed=True, patches=row['patches'])
            if len(row['key']) == len(stored):
                raise CanvasError('idempotency_conflict', 'This key was already used for a different change.')
        found = self.store.get(canvas)
        if found['revision'] != base_revision:
            error = CanvasError('stale_revision', 'The canvas changed since this change was made.', revision=found['revision'])
            raise self._with_changes(error, canvas, base_revision)
        return self.change(canvas, base_revision, stored, build(found['document']), by=by)

    def add_card(self, canvas, base_revision, key, card, links=(), *, by, near=None, segment=None):
        """Add one card and, with it, links to or from cards already there, as one change.

        `card` needs a type; an id and a rectangle are made up when it gives none: the place is beside `near`, else
        beside the first card it links from, else beside the last card of `segment`, else beside the newest card,
        where no card lies. Each link names the other card as `from` or `to`; the new card is the other end. With
        `segment` (a group on the canvas) the card joins that group in the same change."""
        if not isinstance(card, dict):
            raise _invalid('/card', 'a card object')
        if not isinstance(links, (list, tuple)):
            raise _invalid('/links', 'a list of links')
        asked = dict(op='add_card', card=card, links=list(links), near=near)
        if segment is not None:
            asked['segment'] = segment
        stored = self._request_key(key, base_revision, asked)
        identity = card.get('id') or made_id('a', stored, 'card')
        link_ids = [link.get('id') or made_id('l', stored, 'link', index) if isinstance(link, dict) else None
                    for index, link in enumerate(links)]

        def build(document):
            value = dict(card, id=identity)
            group = None
            if segment is not None:
                group = next((s for s in document['segments'] if s['id'] == segment), None)
                if group is None:
                    raise _invalid('/segment', 'a segment on this canvas')
            if 'rect' not in value:
                if near is not None and near not in document['cards']:
                    raise _invalid('/near', 'a card on this canvas')
                sources = [link['from'] for link in links if isinstance(link, dict) and isinstance(link.get('from'), str)]
                members = [c for c in group['cards'] if c in document['cards']] if group else []
                anchor = near if near is not None else sources[0] if sources else members[-1] if members else None
                value['rect'] = free_place(document, card_size(value), anchor)
            operations = [dict(op='add', card=value)]
            for index, link in enumerate(links):
                operations.append(dict(op='link', link=self._link(document, link, link_ids[index], f'/links/{index}', new=identity)))
            if group is not None:
                operations.append(dict(op='join', segment=segment, cards=[identity]))
            return operations
        paths = {'/operations/0/card': '/card',
                 **{f'/operations/{index + 1}/link': f'/links/{index}' for index in range(len(links))}}
        try:
            answer = self._worked_out(canvas, base_revision, stored, by, build)
        except CanvasError as error:
            raise renamed(error, paths) from None
        return dict(answer, card=identity, links=link_ids)

    def link(self, canvas, base_revision, key, link, *, by):
        """Join two cards: {from, to, use} with optional ports, order and (for a middle frame) time."""
        stored = self._request_key(key, base_revision, dict(op='link', link=link))
        identity = (link.get('id') if isinstance(link, dict) else None) or made_id('l', stored, 'link')
        try:
            answer = self._worked_out(canvas, base_revision, stored, by,
                                      lambda document: [dict(op='link', link=self._link(document, link, identity, '/link'))])
        except CanvasError as error:
            raise renamed(error, {'/operations/0/link': '/link'}) from None
        return dict(answer, link=identity)

    def _link(self, document, link, identity, path, new=None):
        """The store's link from the shorter form callers write: ends as card ids, the ports the page draws (out, and
        the use), order after the links already there. `new` is the card being added in the same change; it stands
        for the end the link leaves out. Every other field goes to the store as written, which checks it."""
        if not isinstance(link, dict):
            raise _invalid(path, 'a link {from, to, use}')
        ends = {}
        for end in ('from', 'to'):
            value = link.get(end, new)
            if isinstance(value, dict):
                value = value.get('card')
            if not isinstance(value, str):
                raise _invalid(f'{path}/{end}', 'a card id')
            ends[end] = value
        if new is not None and new not in ends.values():
            raise _invalid(path, 'a link with the new card at one end: give only `from` or only `to`')
        value = {name: item for name, item in link.items() if name not in ('id', 'from', 'to', 'from_port', 'to_port')}
        value.update(id=identity, to=dict(card=ends['to'], port=link.get('to_port', link.get('use'))),
                     **{'from': dict(card=ends['from'], port=link.get('from_port', 'out'))})
        if 'order' not in value:
            same = [other['order'] for other in document['links'].values()
                    if other['to']['card'] == ends['to'] and other['use'] == value.get('use')]
            value['order'] = (max(same) + 1) if same else 1
        return value

    def update_card(self, canvas, base_revision, key, card, fields, *, by):
        """Change fields of one card (title, text, settings, rect, locked, current)."""
        if not isinstance(fields, dict) or not fields:
            raise _invalid('/set', 'the fields to change: ' + ', '.join(canvas_store.UPDATABLE))
        try:
            return self.change(canvas, base_revision, key, [dict(op='update', id=card, set=fields)], by=by)
        except CanvasError as error:
            raise renamed(error, {'/operations/0/id': '/card', '/operations/0/set': '/set', '/operations/0': ''}) from None

    # Running ----------------------------------------------------------------------------------------------
    @property
    def runner(self):
        runner = self._runner if self._runner is not None else getattr(self.canvases, 'runner', None)
        if runner is not None and self._hooked is not runner:
            # A run records the cast card revisions each new version is made with, for "Character updated".
            # The run layer is set up after the canvas routes, so the hook is put on when the runner is first seen.
            self._hooked = runner
            if hasattr(runner, 'record_cast'):
                runner.record_cast = self.proposals.record_cast
        return runner

    def _need_runner(self):
        runner = self.runner
        if runner is None:
            raise CanvasError('not_ready', 'Cards cannot be run in this installation yet.')
        return runner

    def plan(self, canvas, cards, scope='card'):
        """What running `cards` would do: one row per card with its estimate, the total, and the cards skipped."""
        runner = self._need_runner()
        try:
            return runner.plan(canvas, cards, scope)
        except CanvasError:
            raise
        except ValueError as error:
            raise self._run_error(error, canvas, None) from None

    def run(self, canvas, base_revision, key, cards, scope='card', *, by):
        """Run cards as they stand at `base_revision`; each gets a new version at once. A canvas that changed since
        is refused like any other write: what would run is no longer what the caller read."""
        if isinstance(base_revision, bool) or not isinstance(base_revision, int):
            raise _invalid('/base_revision', 'the revision the change was based on')
        runner = self._need_runner()
        try:
            return runner.run(canvas, cards, scope, key, base_revision=base_revision, by=by)
        except CanvasError as error:
            raise self._with_changes(error, canvas, base_revision) from None
        except ValueError as error:
            raise self._run_error(error, canvas, base_revision) from None

    def _run_error(self, error, canvas, base_revision):
        """The run layer's own refusal (canvas_objects.RunError: a stable code and fields) as the store's kind of
        error, so every caller of these operations meets one vocabulary. Anything else is not ours to rename."""
        code, fields = getattr(error, 'code', None), getattr(error, 'fields', None)
        if not isinstance(code, str) or not isinstance(fields, dict):
            raise error
        if code == 'stale_revision':
            revision = fields.get('revision')
            return self._with_changes(CanvasError('stale_revision', 'The canvas changed since it was planned.',
                                                  revision=revision), canvas, base_revision)
        if code == 'not_ready':
            return CanvasError('not_ready', 'Cards cannot be run in this installation yet.')
        if code == 'busy':
            # Runs on one canvas take turns; the same request again succeeds once the other one has started.
            return CanvasError('busy', 'Another run on this canvas is starting; send the same request again shortly.')
        where = RUN_PATHS.get(code, '/cards')
        return CanvasError('invalid', RUN_RULES.get(code, 'cards that can run; plan names what stops each one'), path=where)

    # Proposals --------------------------------------------------------------------------------------------
    @property
    def proposals(self):
        with self._lock:
            if self._proposals is None:
                from . import canvas_proposals
                self._proposals = canvas_proposals.Proposals(self.store, apply=self.change)
            return self._proposals

    def proposal_list(self, canvas, *, open_only=False):
        self.store.get(canvas)          # not_found for a canvas that does not exist
        return dict(proposals=self.proposals.list(canvas, open_only=open_only))

    def proposal(self, canvas, identity):
        return self.proposals.get(canvas, identity)

    def submit_proposal(self, canvas, base_revision, key, items, *, by, summary=None, estimate_s=None, parent=None):
        """Store a proposal against `base_revision` (the current one; stale_revision otherwise, with what changed)."""
        try:
            proposal = self.proposals.submit(canvas, base_revision, key, items, by=by, summary=summary,
                                             estimate_s=estimate_s, parent=parent)
        except CanvasError as error:
            raise self._with_changes(error, canvas, base_revision) from None
        self._told(canvas, proposal)
        return proposal

    def propose_or_apply(self, canvas, base_revision, key, items, *, by, summary=None, spent_s=0.0):
        """What the assistant does with a step: apply it at once when the canvas's autonomy setting allows, else
        propose it. Either way the step is kept as a proposal, so what was done and by whom can be read and reverted.

        The setting is the document's settings.autonomy. A time budget adds up per canvas from the setting's last
        change: the steps assistants applied on their own count their estimate until their runs are over, then their
        actual time; what the user accepted does not count. A step goes ahead only when its estimate (the plan's;
        unknown counts as too long) fits in what is left. Returns {decision, proposal, budget, ...accept's answer
        when applied}; budget is {budget_s, spent_s, left_s}, with nulls when the setting has no budget."""
        if not isinstance(items, list):
            raise _invalid('/items', 'a list of items')
        with self._lock:
            lock = self._budget_locks.setdefault(canvas, threading.Lock())
        with lock:
            return self._propose_or_apply(canvas, base_revision, key, items, by=by, summary=summary, spent_s=spent_s)

    def _propose_or_apply(self, canvas, base_revision, key, items, *, by, summary, spent_s):
        from . import canvas_proposals
        found = self.store.get(canvas)
        setting = (found['document'].get('settings') or {}).get('autonomy')
        changes = any(isinstance(item, dict) and item.get('ops') for item in items)
        runs = [item['run'] for item in items if isinstance(item, dict) and isinstance(item.get('run'), dict)]
        estimate = None
        if runs:
            estimate = 0.0
            for run in runs:
                try:
                    planned = self.plan(canvas, run.get('cards'), run.get('scope', 'card'))
                    total = planned.get('total_s')
                    blocked = any(row.get('problems') for row in planned.get('rows', ()))
                    estimate += float('inf') if blocked or not isinstance(total, (int, float)) else total
                except (CanvasError, ValueError, TypeError):
                    estimate = float('inf')
        # spent() counts steps recorded after a revision. A step that changed nothing on the canvas (a run alone) is
        # recorded at the revision the setting's change made, and it can only have come after that change.
        spent = self.proposals.spent(canvas, self._setting_revision(canvas) - 1) + (spent_s or 0.0)
        level = canvas_proposals.autonomy(setting)
        budget = dict(budget_s=level['budget_s'], spent_s=round(spent, 1) if level['budget_s'] else None,
                      left_s=round(max(0.0, level['budget_s'] - spent), 1) if level['budget_s'] else None)
        decision = canvas_proposals.decide(setting, changes=changes, run_estimate_s=estimate, spent_s=spent)
        known = estimate if estimate not in (None, float('inf')) else None
        proposal = self.submit_proposal(canvas, base_revision, key, items, by=by, summary=summary, estimate_s=known)
        if decision != 'apply':
            return dict(decision='propose', proposal=proposal, budget=budget)
        accepted = self.accept_proposal(canvas, proposal['id'], None, key + '.auto', by=by)
        jobs = {ref for started in accepted.get('started', ()) for run in started.get('runs', ())
                for ref in [run.get('ref')] if isinstance(ref, str)}
        self.proposals.record_spent(canvas, key, self.store.get(canvas)['revision'], known or 0.0, by=by)
        if jobs:
            with self._lock:
                self._steps[(canvas, key)] = dict(jobs=jobs, done=set(), started=self.clock())
        elif known:
            self.proposals.settle(canvas, key, 0.0)       # nothing started: no time was used
        if level['budget_s']:
            budget.update(spent_s=round(spent + (known or 0.0), 1), left_s=round(max(0.0, level['budget_s'] - spent - (known or 0.0)), 1))
        return dict(accepted, decision='apply', budget=budget)

    def _setting_revision(self, canvas):
        """The revision of the canvas settings' last change, read from the kept log. When the change is older than
        the kept log (or the log cannot be read), 0: everything assistants did on the canvas counts, which can only
        make the assistant ask sooner, never let it run past its budget; saving the setting again starts afresh."""
        revision = self.store.get(canvas)['revision']
        for _attempt in range(3):
            cursor = max(0, revision - canvas_store.KEEP_OPERATIONS)
            state = self.store.since(canvas, cursor)
            if state['type'] == 'changes':
                for row in reversed(state['changes']):
                    if any(patch.get('area') == 'settings' for patch in row['patches']):
                        return row['revision']
                return 0
            revision = state['revision']
        return 0

    def _settle_steps(self, canvas, views):
        """Steps whose jobs are all over count their actual time from now on: from their start to the last end."""
        finished = []
        with self._lock:
            for (where, key), step in list(self._steps.items()):
                if where != canvas:
                    continue
                step['done'] |= {ref for ref in step['jobs'] if (views.get(ref) or {}).get('state') in FINISHED}
                if step['done'] >= step['jobs']:
                    finished.append((key, self.clock() - step['started']))
                    del self._steps[(where, key)]
        for key, seconds in finished:
            try:
                self.proposals.settle(canvas, key, max(0.0, seconds))
            except Exception:
                log.warning('[FreeVideo] Canvas time budget not settled', exc_info=True)

    def accept_proposal(self, canvas, identity, which, key, *, by):
        """Apply the chosen items (all when `which` is None) and start the runs they carry. Accepting is the
        user's go-ahead for those runs, so no autonomy check stands between. A run that cannot start is reported
        in run_errors with the same words any run gets, never dropped."""
        answer = self.proposals.accept(canvas, identity, 'all' if which is None else which, key, by=by)
        runs, errors = [], []
        if not answer.get('replayed'):
            for run in answer.get('runs', ()):
                started = self._run_accepted(canvas, f'{identity}.{key}.run{run["n"]}', run, by)
                (runs if 'runs' in started else errors).append(dict(n=run['n'], **started))
        self._told(canvas, answer['proposal'])
        return dict(answer, started=runs, run_errors=errors)

    def _run_accepted(self, canvas, key, run, by):
        for _attempt in range(RUN_ATTEMPTS):
            revision = self.store.get(canvas)['revision']
            try:
                done = self.run(canvas, revision, key, run['cards'], run.get('scope', 'card'), by=by)
                return dict(runs=done.get('runs', []), skipped=done.get('skipped', []), revision=done.get('revision'))
            except CanvasError as error:
                if error.code == 'stale_revision':
                    continue
                return dict(error=error.code, path=error.path, message=error.message)
        return dict(error='busy', message='The canvas kept changing; run these cards again.')

    def revert_proposal(self, canvas, identity, which, key, *, by):
        answer = self.proposals.revert(canvas, identity, 'all' if which is None else which, key, by=by)
        self._told(canvas, answer['proposal'])
        return answer

    def decline_proposal(self, canvas, identity, which):
        proposal = self.proposals.decline(canvas, identity, 'all' if which is None else which)
        self._told(canvas, proposal)
        return proposal

    def keep(self, canvas, card, version, revisions):
        """The user keeps a version although cast cards it used changed; the waiting list is sent again."""
        self.proposals.keep(canvas, card, version, revisions)
        return dict(rows=self._publish_waiting(canvas, force=True))

    def waiting(self, canvas):
        """What waits on the user on this canvas, newest first: open proposals, failed runs, shots whose cast
        changed. The page and agents read the same list."""
        from . import canvas_proposals
        found = self.store.get(canvas)
        document = found['document']
        objects = self.canvases.objects(document)
        proposals = self.proposals
        changes = proposals.cast_changes(canvas, document, self._cast_now())
        rows = canvas_proposals.waiting(document, objects, proposals.list(canvas), proposals.kept(canvas), changes)
        return dict(id=canvas, revision=found['revision'], rows=rows)

    def _cast_now(self):
        if self._cast is not None:
            return self._cast()
        library = getattr(getattr(self.runner, 'jobs', None), 'cast', None)
        if library is None:
            return {}
        try:
            cards = library.list(limit=CAST_LIMIT)['cards']
        except Exception:
            log.warning('[FreeVideo] Cast library unreadable for the waiting list', exc_info=True)
            return {}
        return {card['id']: dict(revision=card.get('revision'), title=card.get('name'), updated_at=card.get('updated_at'))
                for card in cards if isinstance(card, dict) and card.get('id')}

    def _told(self, canvas, proposal):
        """A proposal changed: the pages get its whole view and the waiting list again."""
        self.canvases.publish(canvas, dict(type='proposal', proposal=proposal))
        self._publish_waiting(canvas, force=True)

    def _publish_waiting(self, canvas, *, force=False):
        """Send the waiting list to the pages when it differs from the one last sent to them (always when `force`).
        Only what is sent counts as shown: an agent reading the list does not stand in for the pages."""
        try:
            rows = self.waiting(canvas)['rows']
        except Exception:
            log.warning('[FreeVideo] Canvas waiting list unavailable', exc_info=True)
            return []
        with self._lock:
            send = force or self._shown_waiting.get(canvas) != rows
            if send:
                self._shown_waiting[canvas] = rows
        if send:
            self.canvases.publish(canvas, dict(type='waiting', rows=rows))
        return rows

    def _refresh_waiting(self, canvas):
        try:
            self._publish_waiting(canvas)
        finally:
            with self._lock:
                self._refreshing.discard(canvas)

    # Waiting ----------------------------------------------------------------------------------------------
    def _heard(self, canvas, message):
        if message.get('type') == 'objects' and self._steps and isinstance(message.get('views'), dict):
            self._settle_steps(canvas, message['views'])
        if message.get('type') == 'objects' and self._proposals is not None:
            # A run failed or a version changed: the waiting list may have changed. Worked out off the loop, at
            # most one at a time per canvas, and sent only when its rows differ (progress arrives every second).
            with self._lock:
                start = canvas not in self._refreshing
                self._refreshing.add(canvas)
            if start:
                loop = getattr(self.canvases, 'loop', None)
                if loop is not None and not loop.is_closed():
                    loop.run_in_executor(None, self._refresh_waiting, canvas)
                else:
                    self._refresh_waiting(canvas)
        for waiter in list(self._waiters.get(canvas, ())):
            if message.get('type') == 'objects' and isinstance(message.get('views'), dict):
                waiter['objects'].update(message['views'])
            elif message.get('type') != 'ops':
                continue
            waiter['event'].set()

    async def wait(self, canvas, cursor, seconds=WAIT_MOST):
        """Wait until the canvas has changes after revision `cursor`, or an object on it changes state, or `seconds`
        pass. Returns {revision, changes, objects, reset, again}: `changes` say who changed which cards (read those
        again); `reset` means the log no longer reaches back to `cursor`; `again` means nothing happened yet."""
        deadline = self.clock() + max(0.0, min(WAIT_MOST, float(seconds)))
        waiter = dict(event=asyncio.Event(), objects={})
        group = self._waiters.setdefault(canvas, [])
        # Listen before looking: a change committed between the look and the wait still wakes this up.
        group.append(waiter)
        try:
            while True:
                waiter['event'].clear()
                state = await asyncio.to_thread(self.store.since, canvas, cursor)
                reset = state['type'] != 'changes'
                changes = [] if reset else [dict(revision=row['revision'], by=row['by'], kind=row['kind'], **touched(row['patches']))
                                            for row in state['changes']]
                left = deadline - self.clock()
                if reset or changes or waiter['objects'] or left <= 0:
                    return dict(id=canvas, revision=state['revision'], changes=changes, objects=dict(waiter['objects']),
                                reset=reset, again=not (reset or changes or waiter['objects']))
                try:
                    await asyncio.wait_for(waiter['event'].wait(), left)
                except asyncio.TimeoutError:
                    pass
        finally:
            group.remove(waiter)
            if not group:
                self._waiters.pop(canvas, None)
