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
import math
import threading
import time

from . import canvas_cast, canvas_prompts, canvas_store
from .agent import canvas_words
from .canvas_box import card_box, card_size
from .canvas_store import FROM_PLUGIN, CanvasError, running_jobs, words_mark
from .video_request import new_card

GAP = 40
BESIDE = 120                         # room to the card a new one stands right of: a link between them runs level (links/geometry.ts)
LAID_ACROSS, LAID_DOWN = 160, 48     # room between the cards of a whole laid out together: links and their labels stand in it
LAID_MOST = 6                        # cards one above the other before a second column begins
READ_LIMIT = 200
READ_DEFAULT = 50
WAIT_MOST = 25.0
FINISHED_EVERY = 1.0                # seconds between two looks of finished()
PRESENCE_SECONDS = 10.0
RUN_SCOPES = ('card', 'segment', 'downstream')
DIGEST = 16                         # hex digits of a request's digest in the store key of a worked-out write
ADD_MOST = 1000                     # cards one request names or adds together: 1000 are added in .7 s
FOLLOW_TRIES = 12                   # a write that keeps meeting others tries again on the newest revision this often (follow)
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
             'not_a_picture': 'cards that show a finished picture; to change a video, change its prompt and run it',
             'nothing_to_run': 'at least one card that runs; plan says why each was skipped'}
# What a brief card keeps: enough to choose which cards to read in full.
BRIEF = ('id', 'type', 'title', 'rect', 'locked', 'current', 'ref')
# What a version's row takes from the view of the job or work it points at (the page's contract names them).
RESULT_FIELDS = ('title_by', 'state', 'kind', 'title', 'video', 'poster', 'image', 'width', 'height', 'seconds', 'fps', 'fraction',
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


def below_the_others(document, size, anchor):
    """The place for a card made from `anchor` where others made from it stand near its right: on their left edge, under the
    lowest of them; None without any, or when something lies there."""
    made = {link['to']['card'] for link in document.get('links', {}).values() if link['from']['card'] == anchor and link.get('use') != 'continue'}
    source = card_box(document['cards'][anchor])
    edge = source['x'] + source['w']
    boxes = [box for box in (card_box(document['cards'][card]) for card in made if card in document['cards']) if edge <= box['x'] <= edge + 2 * LAID_ACROSS]
    if not boxes:
        return None
    column = max(boxes, key=lambda box: (sum(other['x'] == box['x'] for other in boxes), -box['x']))
    lowest = max((box for box in boxes if box['x'] == column['x']), key=lambda box: box['y'] + box['h'])
    place = dict(x=lowest['x'], y=lowest['y'] + lowest['h'] + LAID_DOWN, **size)
    return None if any(overlaps(place, card_box(card), GAP - 1) for card in document['cards'].values()) else place


def free_place(document, size, anchor=None):
    """A rectangle of `size` that covers no card: right of `anchor` (a card id) when given, else right of the
    newest card, moving down until it is clear, on the left edge of the card that stands in its way. Cards are where the page draws them (canvas_box), whatever
    width and height they store."""
    cards = document['cards']
    rects = [card_box(card) for card in cards.values()]
    if not rects:
        return dict(x=0, y=0, **size)
    base = card_box(cards[anchor]) if anchor in cards else rects[-1]
    beside = below_the_others(document, size, anchor) if anchor in cards else None
    if beside is not None:
        return beside
    edge = base['x'] + base['w']
    place = dict(x=edge + (BESIDE if anchor in cards else GAP), y=base['y'], **size)      # no link runs to the newest card
    column = [r['x'] for r in rects if r['x'] >= edge + GAP and overlaps(place, r, GAP - 1)]
    if column:
        place['x'] = min(column)
    # Each step moves below at least one more rectangle, so the walk ends within len(rects) steps.
    for _ in range(len(rects) + 1):
        hit = [r for r in rects if overlaps(place, r, GAP - 1)]
        if not hit:
            break
        place['y'] = max(r['y'] + r['h'] for r in hit) + GAP
    return place


def place_before(document, size, target):
    """A rectangle of `size` for a card that goes into `target`: left of it, so that the link runs from left to right as all
    of them do; under those that go into it there already, else level with it, moving down until no card lies there."""
    cards = document['cards']
    rects, into = [card_box(card) for card in cards.values()], card_box(cards[target])
    place = dict(x=into['x'] - BESIDE - size['w'], y=into['y'], **size)
    from_there = {link['from']['card'] for link in document.get('links', {}).values() if link['to']['card'] == target and link.get('use') != 'continue'}
    column = [box for box in (card_box(cards[card]) for card in from_there if card in cards)
              if into['x'] - 2 * LAID_ACROSS <= box['x'] + box['w'] <= into['x'] - GAP]
    if column:
        lowest = max(column, key=lambda box: box['y'] + box['h'])
        place.update(x=min(place['x'], lowest['x']), y=lowest['y'] + lowest['h'] + LAID_DOWN)
    for _ in range(len(rects) + 1):
        hit = [r for r in rects if overlaps(place, r, GAP - 1)]
        if not hit:
            break
        place['y'] = max(r['y'] + r['h'] for r in hit) + GAP
    return place


def numbers_of(links):
    """The place of each of these links into one new card among those of its use, from 1: by the order given, and as they
    are written where none is given or two are the same (0, 1, 2 and 1, 1, 1 are both seen)."""
    places, by_use = [0] * len(links), {}
    for index, link in enumerate(links):
        by_use.setdefault(str(link.get('use')), []).append(index)
    for rows in by_use.values():
        given = lambda index: links[index].get('order')
        numbers = [given(index) for index in rows]
        if all(isinstance(number, (int, float)) and not isinstance(number, bool) for number in numbers):
            rows = sorted(rows, key=given)
        for place, index in enumerate(rows, 1):
            places[index] = place
    return places


def lay_out(document, rows):
    """Places for cards added together, [(id, card, [(source id, use)])]: read from left to right, a card stands to the right of
    all it is made from, those made from the same step one above the other, so that no link runs behind a card, and every step
    is about one middle line. Cards nothing is made from stand as a square. `continue` does not count: shots that carry on
    from one another belong together. The whole stands where no card lies, right of the card there
    already that it is made from. Returns {id: rect}."""
    size = {name: card_size(card) for name, card, _ in rows}
    step = dict.fromkeys(size, 0)
    for _ in rows:                                  # whatever order they are written in; a circle ends with the rounds
        before = dict(step)
        for name, _, sources in rows:
            step[name] = min(len(rows) - 1, 1 + max((step[source] for source, use in sources if source in step and use != 'continue'), default=-1))
        if step == before:
            break
    columns = [[name for name, _, _ in rows if step[name] == at] for at in sorted(set(step.values()))]
    places, x, used = {}, 0, {source for _, _, sources in rows for source, _ in sources}
    for names in columns:
        wide = math.ceil(len(names) / LAID_MOST)
        if len(names) > 3 and not used & set(names):
            wide = math.ceil(math.sqrt(len(names)))
        lines = [names[at:at + wide] for at in range(0, len(names), wide)]
        width, y = max(size[name]['w'] for name in names), 0
        for line in lines:
            for at, name in enumerate(line):
                places[name] = dict(x=x + at * (width + LAID_ACROSS), y=y, **size[name])
            y += max(size[name]['h'] for name in line) + LAID_DOWN
        for name in names:                          # each step about the same middle line
            places[name]['y'] -= (y - LAID_DOWN) / 2
        x += wide * (width + LAID_ACROSS)
    top = min(place['y'] for place in places.values())
    whole = dict(w=max(p['x'] + p['w'] for p in places.values()), h=max(p['y'] + p['h'] for p in places.values()) - top)
    there = [source for _, _, sources in rows for source, _ in sources if source in document['cards']]
    anchor = max(there, key=lambda card: card_box(document['cards'][card])['x'] + card_box(document['cards'][card])['w']) if there else None
    at = free_place(document, whole, anchor)
    if anchor and below_the_others(document, whole, anchor) is None:     # about the middle of what it is made from, where that is free
        box = card_box(document['cards'][anchor])
        middle = dict(at, x=box['x'] + box['w'] + LAID_ACROSS, y=box['y'] + box['h'] / 2 + top)
        if not any(overlaps(middle, card_box(card), GAP - 1) for card in document['cards'].values()):
            at = middle
    return {name: dict(place, x=round(at['x'] + place['x']), y=round(at['y'] + place['y'] - top)) for name, place in places.items()}


def shared(canvases):
    """The one CanvasOps of a server's canvases: the assistant's routes and the Agent's routes use the same one, so
    a wait hears every change and presence is kept in one place."""
    found = getattr(canvases, 'ops', None)
    if found is None:
        from . import canvas_proposals
        found = canvases.ops = CanvasOps(canvases, presence=canvas_proposals.Presence())
    return found


def rewrite_of(card):
    """The object ref of the job writing a prompt enhance card's words now, or None."""
    state = (card.get('settings') or {}).get('enhance')
    job = state.get('job') if isinstance(state, dict) else None
    return 'job:' + job if isinstance(job, str) else None


def merged(now, settings, kind=None):
    """A card's settings with those named changed; null takes one away. kind: the card's type."""
    value = {name: item for name, item in dict(now or {}, **settings).items() if item is not None}
    if settings.get('aspect', 'input') != 'input' or settings.get('width') or settings.get('height'):
        value.pop('aspect_free', None)      # a frame named here is chosen (canvas_store._chosen)
    if isinstance(now, dict) and settings.get('name') and settings['name'] != now.get('name'):
        for noted in ('fits', 'image_model'):  # what a LoRA card kept of its file: another file has its own
            if settings.get(noted) is None:
                value.pop(noted, None)
    if kind != 'shot':
        return value
    if settings.get('quality') is not None and 'by_model' not in settings:
        value.pop('by_model', None)         # a quality named here is that of the video whichever model makes it (video_request.BY_MODEL)
    aspect, size = settings.get('aspect'), canvas_store._size(now or {})
    named = isinstance(aspect, str) and canvas_store.FRAME.fullmatch(aspect)
    if named and size and not {'width', 'height', 'megapixels'} & settings.keys():
        # A request takes a size over a frame: left as it was, the frame named here would change nothing. Its pixels stay.
        from .recipe import aspect_of
        if aspect_of(*(round(side) for side in size)) == aspect:          # the size it has is that frame already, and stays (page: draft.ts)
            value = {name: item for name, item in value.items() if name not in ('aspect', 'aspect_before', 'aspect_drawn')}
        else:
            value = canvas_store.in_frame(value, aspect)
    elif canvas_store._size(settings) and aspect is None and value.get('aspect') != canvas_store.FOLLOWS:
        value.pop('aspect', None)           # a size named here is not of the frame it had
    return value


def merged_settings(document, operations):
    """The operations with every update's settings put into those the card has by then, the operations before it included: one
    that names a length alone does not take the words away. What is no such update stays as it is, for the store to judge."""
    found, now, types = [], {}, {}
    for operation in operations if isinstance(operations, list) else ():
        kind, identity = (operation.get('op'), operation.get('id')) if isinstance(operation, dict) else (None, None)
        card = operation.get('card') if kind == 'add' else None
        if isinstance(card, dict) and isinstance(card.get('id'), str):
            card = new_card(card)
            operation = dict(operation, card=card)
            now[card['id']], types[card['id']] = card.get('settings'), card.get('type')
        fields = operation.get('set') if kind == 'update' and isinstance(identity, str) else None
        if isinstance(fields, dict) and isinstance(fields.get('settings'), dict):
            stored = document['cards'].get(identity) or {}
            before = now[identity] if identity in now else stored.get('settings')
            now[identity] = merged(before if isinstance(before, dict) else None, fields['settings'], types.get(identity, stored.get('type')))
            operation = dict(operation, set=dict(fields, settings=now[identity]))
        found.append(operation)
    return found


def by_hand(document, operations):
    """The operations with words written straight into a prompt enhance card marked as written by hand (settings.enhance.
    edited), as the page marks them: the next run keeps them and writes nothing over them."""
    marked = []
    for operation in operations:
        kind = operation.get('op') if isinstance(operation, dict) else None
        fields = operation.get('card' if kind == 'add' else 'set') if kind in ('add', 'update') else None
        now = document['cards'].get(operation.get('id')) if kind == 'update' and isinstance(operation.get('id'), str) else fields if kind == 'add' else None
        if isinstance(fields, dict) and isinstance(now, dict) and now.get('type') == 'enhance' and isinstance(fields.get('text'), str) and fields['text'].strip():
            before = now.get('settings') if isinstance(now.get('settings'), dict) else {}
            settings = fields['settings'] if isinstance(fields.get('settings'), dict) else before
            state = settings.get('enhance') if isinstance(settings.get('enhance'), dict) else {}
            if kind == 'add' and not state or kind == 'update' and settings.get('enhance') == before.get('enhance') and fields['text'] != now.get('text'):
                state = dict({name: value for name, value in state.items() if name != 'failed'}, edited=True)
                operation = dict(operation, **{'card' if kind == 'add' else 'set': dict(fields, settings=dict(settings, enhance=state))})
        marked.append(operation)
    return marked


class CanvasOps:
    """The operations on canvases. `canvases` is canvas_routes.Canvases (its store, its publish, its object views and,
    once the run layer is there, its runner). Methods are plain calls that may wait on the store; wait() is the one
    coroutine and runs on the server's loop."""

    def __init__(self, canvases, *, presence=None, runner=None, proposals=None, cast=None, clock=time.monotonic):
        self.canvases, self.store = canvases, canvases.store
        self.presence, self._runner, self.clock = presence, runner, clock
        from .canvas_proposals import Presence
        self._pointers = {}             # canvas -> {n: steps so far, busy: the pointers under way} (step)
        self._hands = Presence()        # the cards a person has in hand: an assistant leaves them alone (hold)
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
        from .canvas_join import Joins
        self.joins = Joins(self)
        self.working = None         # canvas_working.Working, set where the assistant's conversations are (agent/routes)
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
                    objects=self._views(page), joins=self.joins.states(canvas), next=page[-1]['id'] if more and page else None)

    def _card(self, card, detail):
        if detail != 'brief':
            return canvas_prompts.without(card)
        brief = {name: card[name] for name in BRIEF if name in card}
        brief['versions'] = len(card.get('versions') or ())
        return brief

    def _views(self, cards):
        refs = set()
        for card in cards:
            if card.get('ref'):
                refs.add(card['ref'])
            refs.update(version['ref'] for version in card.get('versions') or () if version.get('ref'))
            if card.get('type') == 'enhance' and rewrite_of(card):
                refs.add(rewrite_of(card))
            refs.update('job:' + job for job in running_jobs(card))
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
            rows.append(dict(card=card['id'], type=card['type'], title=canvas_words.title_of_card(card), current=card.get('current'),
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
        if self.presence is None or not cards or not isinstance(by, str) or by.partition(':')[0] == 'page':      # a tab names itself page:<id>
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
                return self.canvases.committed(canvas, dict(row, key=stored, replayed=True), 'change', ())
            if len(row['key']) == len(stored):
                raise CanvasError('idempotency_conflict', 'This key was already used for a different change.')
        found = self.store.get(canvas)
        if found['revision'] != base_revision:
            error = CanvasError('stale_revision', 'The canvas changed since this change was made.', revision=found['revision'])
            raise self._with_changes(error, canvas, base_revision)
        return self.change(canvas, base_revision, stored, by_hand(found['document'], build(found['document'])), by=by)

    def change_worked(self, canvas, base_revision, key, operations, *, by):
        """change() for a request that may be sent again at another revision: the same `key` and operations find their
        first answer whatever revision either was sent at (follow). As in update_card, the settings an update names are
        changed and the card's others stay."""
        stored = self._request_key(key, base_revision, dict(op='change', operations=operations))
        return self._worked_out(canvas, base_revision, stored, by, lambda document: merged_settings(document, operations))

    def follow(self, canvas, base_revision, conflicts, send):
        """send(revision) for a write asked for at `base_revision`, so that several can be under way at once.

        When the canvas moved on meanwhile, the write goes on the newest revision, unless conflicts(changes) says that
        something it depends on changed since the caller read it: then it is refused as stale, with those changes. The
        ones that clash keep their order that way, and the others need not wait for each other."""
        revision = base_revision
        for left in reversed(range(FOLLOW_TRIES)):
            try:
                return send(revision)
            except CanvasError as error:
                if error.code != 'stale_revision' or not isinstance(getattr(error, 'revision', None), int):
                    raise
                error = self._with_changes(error, canvas, base_revision)
                if not left or not error.changed or conflicts(error.changed):
                    raise error from None
                revision = error.revision

    # What an assistant does, step by step ------------------------------------------------------------------
    def step(self, canvas, action, acts, *, turn=None, say=None):
        """An assistant starts something on the canvas: the open pages hear {type: 'step', turn, n, pointer, action, acts,
        state: 'start', say?} and may show it. `n` counts the steps of this canvas; `pointer` is the lowest number no
        other step under way has, so steps made at once have one each. Returns end(state, acts=None, **more), which
        tells them how it went ('done' or 'refused') and frees the pointer."""
        with self._lock:
            row = self._pointers.setdefault(canvas, dict(n=0, busy=set()))
            row['n'] += 1
            pointer = next(n for n in range(len(row['busy']) + 1) if n not in row['busy'])
            row['busy'].add(pointer)
            message = dict(type='step', turn=turn, n=row['n'], pointer=pointer, action=action, acts=acts)
        self.canvases.publish(canvas, dict(message, state='start', **({'say': say} if say else {})))

        def end(state, acts=None, **more):
            with self._lock:
                row['busy'].discard(pointer)
            self.canvases.publish(canvas, dict(message, state=state, acts=message['acts'] if acts is None else acts, **more))
        end.n, end.pointer = message['n'], pointer      # a step that asks a page for something (tidy) names itself by them
        return end

    def _cancel(self, jobs):
        """Cancel those of `jobs` that are not over; the ones that were cancelled."""
        if not jobs or self.canvases.cancel is None:
            return []
        views, cancelled = self.canvases.resolve({'job:' + job for job in jobs}) or {}, []
        for job in sorted(jobs):
            if (views.get('job:' + job) or {}).get('state') not in ('waiting', 'queued', 'running'):
                continue
            try:
                self.canvases.cancel(job)
                cancelled.append(job)
            except Exception:
                log.warning('[FreeVideo] A canvas job could not be cancelled', exc_info=True)
        return cancelled

    def _cast_look(self, card):
        """The card with what a scene or a prop keeps of the library's (canvas_cast), before a place is looked for at its size."""
        jobs, ref = getattr(self.runner, 'jobs', None), card.get('ref')
        if card.get('type') != 'cast' or card.get('settings') or card.get('natural') or not isinstance(ref, str) or not ref.startswith('cast:') or jobs is None:
            return card
        try:
            return dict(card, **canvas_cast.look(jobs.cast.get(ref[5:])))
        except Exception:  # noqa: BLE001 - not in the library: the change itself says so
            return card

    def add_card(self, canvas, base_revision, key, card, links=(), *, by, near=None, segment=None):
        """Add one card and, with it, links to or from cards already there, as one change.

        `card` needs a type; an id and a rectangle are made up when it gives none: the place is beside `near`, else
        beside the first card it links from, else beside the last card of `segment`, else beside the newest card,
        where no card lies; one that only goes into others stands left of the first of them (place_before). Each link names the other card as `from` or `to`; the new card is the other end. With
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

        def numbered(link, index):
            # Several links of one use into the new card play, or are read, in the order they were written.
            if links[index].get('order') is not None or link['to']['card'] != identity:
                return link
            return dict(link, order=1 + sum(1 for other in links[:index] if isinstance(other, dict) and other.get('use') == link['use'] and 'to' not in other))

        def build(document):
            value = self._cast_look(dict(card, id=identity))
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
                into = [link.get('to') for link in links if isinstance(link, dict) and link.get('to') is not None]
                into = [end.get('card') if isinstance(end, dict) else end for end in into]
                if not sources and into and isinstance(into[0], str) and into[0] in document['cards'] and near in (None, *into):
                    value['rect'] = place_before(document, card_size(value), into[0])
                else:
                    value['rect'] = free_place(document, card_size(value), anchor)
            operations = [dict(op='add', card=new_card(value))]
            for index, link in enumerate(links):
                operations.append(dict(op='link', link=numbered(self._link(document, link, link_ids[index], f'/links/{index}', new=identity), index)))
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

    def add_cards(self, canvas, base_revision, key, cards, *, by):
        """Add several cards and the links between them as one change. Each is {key, card, links}: a link names a card of
        this same request by its key, or one already there by its id, and leads from it into the new card. They are placed
        together from left to right (lay_out), where no card lies. Returns `cards`, {key: card id}."""
        if not isinstance(cards, list) or not cards or len(cards) > ADD_MOST or not all(
                isinstance(row, dict) and isinstance(row.get('key'), str) and isinstance(row.get('card'), dict) for row in cards):
            raise _invalid('/cards', 'a list of 1-%d {key, card, links}' % ADD_MOST)
        names = [row['key'] for row in cards]
        if len(set(names)) != len(names):
            raise _invalid('/cards', 'cards with a different key each')
        stored = self._request_key(key, base_revision, dict(op='add_cards', cards=cards))
        ids = {name: made_id('a', stored, 'card', index) for index, name in enumerate(names)}

        def build(document):
            there = dict(document['cards'])
            placed, adding, linking = dict(document, cards=there), [], []
            rows = []
            for at, row in enumerate(cards):
                links = row.get('links') or []
                if not isinstance(links, list) or not all(isinstance(link, dict) and isinstance(link.get('from'), str) for link in links):
                    raise _invalid(f'/cards/{at}/links', 'links {from, use} into this card')
                value = dict(row['card'], id=ids[row['key']])
                rows.append((value['id'], value, [(ids.get(link['from'], link['from']), link.get('use')) for link in links]))
                there[value['id']] = dict(value, type=value.get('type'))
                adding.append(dict(op='add', card=new_card(value)))
                for index, (link, (source, _), number) in enumerate(zip(links, rows[-1][2], numbers_of(links))):
                    linking.append((f'/cards/{at}/links/{index}', self._link(
                        placed, dict(link, **{'from': source, 'to': value['id'], 'order': number}),
                        made_id('l', stored, 'link', at, index), f'/cards/{at}/links/{index}')))
            places = lay_out(document, rows)
            for op in adding:
                op['card']['rect'] = places[op['card']['id']]
            paths.update({f'/operations/{index}/card': f'/cards/{index}/card' for index in range(len(adding))})
            paths.update({f'/operations/{len(adding) + index}/link': path for index, (path, _) in enumerate(linking)})
            return adding + [dict(op='link', link=link) for _, link in linking]
        paths = {}
        try:
            answer = self._worked_out(canvas, base_revision, stored, by, build)
        except CanvasError as error:
            raise renamed(error, paths) from None
        return dict(answer, cards=ids)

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
        """Change fields of one card (title, text, settings, rect, locked, current). The settings named are changed and
        the card's others stay (null takes one away); an update operation of the page (change) replaces them whole."""
        if not isinstance(fields, dict) or not fields:
            raise _invalid('/set', 'the fields to change: ' + ', '.join(canvas_store.UPDATABLE))
        settings = fields.get('settings')

        def build(document):
            now = (document['cards'].get(card) or {}) if isinstance(card, str) else {}
            return [dict(op='update', id=card, set=dict(fields, settings=merged(now.get('settings'), settings, now.get('type'))))]
        try:
            if not isinstance(settings, dict):
                return self.change_worked(canvas, base_revision, key, [dict(op='update', id=card, set=fields)], by=by)
            stored = self._request_key(key, base_revision, dict(op='update_card', card=card, set=fields))
            return self._worked_out(canvas, base_revision, stored, by, build)
        except CanvasError as error:
            raise renamed(error, {'/operations/0/id': '/card', '/operations/0/set': '/set', '/operations/0': ''}) from None

    # A person's hands on the canvas ------------------------------------------------------------------------
    def hold(self, canvas, by, cards, ttl_s):
        """A page says which cards its person is dragging, typing in or has open, for `ttl_s` seconds (0: let go). Said
        again while it lasts; a page that is gone lets go by itself."""
        self.store.get(canvas)          # not_found for a canvas that does not exist
        self._hands.mark(canvas, by, cards, ttl_s)
        return dict(cards=self.in_hand(canvas))

    def in_hand(self, canvas, cards=None):
        """The cards of the canvas a person has in hand now; only those among `cards` when given."""
        held = sorted({row['card'] for row in self._hands.editing(canvas)})
        there = self.store.get(canvas)['document']['cards'] if held else ()
        held = [card for card in held if card in there]
        return held if cards is None else [card for card in held if card in cards]

    # One sentence as one step ------------------------------------------------------------------------------
    def turn(self, canvas, turn):
        """What an assistant did for one message (CanvasStore.turn), `work`, how far it is (canvas_working; None when not
        known), `doing`, what it is at between two steps, `missing`, what it said only the person can add, or None, and `film`, {card, shots, seconds} of the last
        video it joined for it, or None."""
        answer = self.store.turn(canvas, turn)
        document, film = self.store.get(canvas)['document'], None
        for card in document['cards'].values():
            joined = (card.get('settings') or {}).get('joined') if card['type'] == 'join' else None
            if not isinstance(joined, dict) or joined.get('card') not in document['cards']:
                continue
            versions = document['cards'][joined['card']].get('versions') or [{}]
            # Its last version is the film: the card made again by itself is no film joined.
            if joined['card'] in (answer['added'] or ()) or joined['card'] in (answer['ran'] or ()) and versions[-1].get('ref') == joined.get('ref'):
                try:
                    shots = len(json.loads(joined['sources']))
                except (KeyError, TypeError, ValueError):
                    continue
                view = (self.canvases.resolve({joined['ref']}) or {}).get(joined['ref']) or {}
                film = dict(card=joined['card'], shots=shots, seconds=view.get('seconds'))
        return dict(answer, work=self.working.work(turn) if self.working else None,
                    doing=self.working.doing(turn) if self.working else None,
                    missing=self.working.missing(turn) if self.working else None, film=film)

    def step_turn(self, canvas, turn, key, *, by, redo=False):
        """Take back (or make again) everything an assistant changed for one sentence. What was still being made for a
        card that goes, or a version that goes, is cancelled; a finished work stays in the library."""
        result = (self.store.redo_turn if redo else self.store.undo_turn)(canvas, turn, key, by=by)
        kind = 'redo' if redo else 'undo'
        answer = self.canvases.committed(canvas, result, kind, [dict(op=kind)])
        if not redo:
            self.joins.stop(turn=turn)
        cancelled = [] if redo or answer['replayed'] else self._cancel(result['gone'])
        return dict(answer, kept=result['kept'], cancelled=cancelled)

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

    def plan(self, canvas, cards, scope='card', *, sentence=None):
        """What running `cards` would do: one row per card with its estimate, the total, and the cards skipped. `sentence`: run."""
        runner = self._need_runner()
        try:
            return runner.plan(canvas, cards, scope, **({'sentence': sentence} if sentence else {}))
        except CanvasError:
            raise
        except ValueError as error:
            raise self._run_error(error, canvas, None) from None

    def run(self, canvas, base_revision, key, cards, scope='card', *, by, edit=None, sentence=None):
        """Run cards as they stand at `base_revision`; each gets a new version at once. A canvas that changed since
        is refused like any other write: what would run is no longer what the caller read. With `edit` the pictures the
        cards show are changed as those words say (canvas_objects.edited_in_place). `sentence`: what the person said on this
        computer that an assistant runs them for (Sessions.said_here); without one no plugin card runs."""
        if edit is not None and (scope != 'card' or not edit.strip()):
            raise _invalid('/edit', 'what to change, for named cards (scope card)')
        if isinstance(base_revision, bool) or not isinstance(base_revision, int):
            raise _invalid('/base_revision', 'the revision the change was based on')
        self.store.listed(canvas)       # nothing is made for a canvas in Recently deleted, a joined film neither
        joins = []
        if scope == 'card' and isinstance(cards, list):
            found = self.store.get(canvas)
            joins = [card for card in cards if isinstance(card, str) and (found['document']['cards'].get(card) or {}).get('type') == 'join']
        if edit is not None and isinstance(cards, list):
            return self._run_edit(canvas, base_revision, key, cards, edit, by, sentence)
        if joins and len(joins) == len(cards):
            if found['revision'] != base_revision and not self.joins.asked(canvas, joins, key):
                error = CanvasError('stale_revision', 'The canvas changed since it was read.', revision=found['revision'])
                raise self._with_changes(error, canvas, base_revision)
            return dict(revision=found['revision'], runs=[], skipped=[], joins=[self.joins.start(canvas, card, key, by=by) for card in joins])
        runner = self._need_runner()
        try:
            answer = runner.run(canvas, [card for card in cards if card not in joins] if joins else cards, scope, key,
                                base_revision=base_revision, by=by, **({'sentence': sentence} if sentence else {}))
            # Only now: the videos this same request makes are the ones to wait for.
            return dict(answer, joins=[self.joins.start(canvas, card, key, by=by) for card in joins]) if joins else answer
        except CanvasError as error:
            raise self._with_changes(error, canvas, base_revision) from None
        except ValueError as error:
            raise self._run_error(error, canvas, base_revision) from None

    def run_again(self, canvas, key, *, by):
        """The answer of the run this key already made; refused once its cards would be made from something else."""
        try:
            return self._need_runner().run(canvas, [], 'card', key, by=by)
        except CanvasError:
            raise
        except ValueError as error:
            raise self._run_error(error, canvas, None) from None

    def _run_edit(self, canvas, base_revision, key, cards, words, by, sentence=None):
        """Change the pictures `cards` show as `words` say: a picture card gets a new version; a photo the user brought
        (a media card) stays as it is, and a new picture card linked from it is made beside it, in its shape. The new
        cards stand to one another as the photos do. Answers {cards: [{from, card}]} for those."""
        from . import canvas_objects
        runner = self._need_runner()
        if runner.jobs is None:
            raise CanvasError('not_ready', 'Cards cannot be run in this installation yet.')
        cards = list(dict.fromkeys(card for card in cards if isinstance(card, str)))
        before = self.store.get(canvas)['document']['cards']
        photos = []
        for index, card in enumerate(cards):
            found = before.get(card)
            if found is None:
                raise _invalid(f'/cards/{index}', 'a card on this canvas')
            if found['type'] == 'media' and canvas_objects.source_kind(found) == 'image':
                photos.append(card)
            elif found['type'] != 'image':
                raise _invalid(f'/cards/{index}', RUN_RULES['not_a_picture'])
        try:
            made = {}
            if not runner.earlier_run(key):     # asked again: nothing to look at, the answer is known
                runner.shown_pictures(dict(cards=before), [card for card in cards if card not in photos])
            if photos:
                stored = self._request_key(key, base_revision, dict(op='edit', cards=cards, edit=words))
                made = {card: made_id('a', stored, 'edit', card) for card in photos}

                def build(document):
                    boxes = {card: card_box(document['cards'][card]) for card in photos}
                    left, top = (min(box[side] for box in boxes.values()) for side in ('x', 'y'))
                    size = dict(w=max(box['x'] + box['w'] for box in boxes.values()) - left,
                                h=max(box['y'] + box['h'] for box in boxes.values()) - top)
                    place = free_place(document, size, max(photos, key=lambda card: boxes[card]['x'] + boxes[card]['w']))
                    operations = []
                    for card in photos:
                        photo, shape = document['cards'][card], runner.photo_size(document['cards'][card])
                        new = dict(id=made[card], type='image', settings=dict(prompt=words, **shape), **(dict(title=photo['title']) if photo.get('title') else {}))
                        plugin = canvas_words.whose(photo, photo.get('title'))
                        if plugin:      # the name it takes over stays the plugin's
                            new['settings'][FROM_PLUGIN] = dict(also={words_mark(photo['title']): plugin})
                        new['rect'] = dict(card_size(new), x=place['x'] + boxes[card]['x'] - left, y=place['y'] + boxes[card]['y'] - top)
                        operations.append(dict(op='add', card=new))
                        operations.append(dict(op='link', link=self._link(document, {'from': card, 'use': 'refine'}, made_id('l', stored, 'edit', card),
                                                                          '/cards', new=made[card])))
                    return operations
                written = self._worked_out(canvas, base_revision, stored, by, build)
                base_revision = max(base_revision, written['revision'])
                if written.get('replayed') and not runner.earlier_run(key):
                    # Asked again after a refusal took the new cards away: they come back with their links, and the run is tried again.
                    now = self.store.get(canvas)
                    away = [card for card in made.values() if card not in now['document']['cards']]
                    if away:
                        base_revision = self.change(canvas, now['revision'], made_id('k', stored, 'again', now['revision']),
                                                    [dict(op='restore', id=card) for card in away], by=by)['revision']
            try:
                answer = runner.run(canvas, [made.get(card, card) for card in cards], 'card', key, base_revision=base_revision, by=by,
                                    edit=words, beside=list(made.values()), **({'sentence': sentence} if sentence else {}))
            except Exception as error:
                # Refused with nothing under way: no empty card stays behind. Otherwise the same request goes on with them.
                if made and getattr(error, 'code', None) not in ('stale_revision', 'busy') and not runner.earlier_run(key):
                    now = self.store.get(canvas)['revision']
                    self.change(canvas, now, made_id('k', stored, 'refused', now),
                                [dict(op='remove', id=card) for card in made.values()], by=by)
                raise
            return dict(answer, cards=[dict({'from': card}, card=new) for card, new in made.items()]) if made else answer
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
        if code == 'idempotency_conflict':
            return CanvasError(code, str(error))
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
        estimate, untimed = None, False
        if runs:
            estimate = 0.0
            for run in runs:
                try:
                    planned = self.plan(canvas, run.get('cards'), run.get('scope', 'card'))
                    total, untimed = planned.get('total_s'), untimed or planned.get('untimed') is True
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
        proposal = self.submit_proposal(canvas, base_revision, key, items, by=by, summary=summary,
                                        estimate_s=None if untimed else known)        # a time nobody measured is not shown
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
            elif message.get('type') == 'join' and message['state'] in ('done', 'failed'):
                waiter['objects']['join:' + message['card']] = {name: value for name, value in message.items() if name != 'type'}
            elif message.get('type') != 'ops':
                continue
            waiter['event'].set()

    def under_way(self, canvas):
        """What the canvas is being made at now: {revision, making: [card], ended: [{card, state}] (the newest version of a
        card that could not be made), joins}."""
        from .canvas_join import ACTIVE
        found = self.document(canvas)
        cards, joins = found['document']['cards'], self.joins.states(canvas)
        views, making, ended = self._views(cards.values()), [], []
        for card in cards.values():
            refs = [version.get('ref') for version in card.get('versions') or ()] + ['job:' + job for job in running_jobs(card)]
            states = [(views.get(ref) or {}).get('state') for ref in refs]
            if any(state in ACTIVE for state in states) or card['type'] == 'enhance' and (views.get(rewrite_of(card)) or {}).get('state') in ACTIVE:
                making.append(card['id'])
            elif card['type'] == 'enhance' and ((card.get('settings') or {}).get('enhance') or {}).get('failed'):
                ended.append(dict(card=card['id'], state='failed'))
            elif states and states[-1] in ('failed', 'cancelled'):
                ended.append(dict(card=card['id'], state=states[-1]))
        making += [row['card'] for row in joins if row['state'] in ('waiting', 'running')]
        return dict(revision=found['revision'], making=making, ended=ended, joins=joins)

    async def finished(self, canvas, seconds, broken=lambda: False):
        """Wait until nothing on the canvas is being made, `broken` says to stop waiting, or `seconds` pass. Returns
        under_way, with again: something is still being made."""
        deadline = self.clock() + max(0.0, float(seconds))
        while True:
            state = await asyncio.to_thread(self.under_way, canvas)
            left = deadline - self.clock()
            if not state['making'] or left <= 0 or await asyncio.to_thread(broken):
                return dict(state, id=canvas, again=bool(state['making']))
            await asyncio.sleep(min(FINISHED_EVERY, left))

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
