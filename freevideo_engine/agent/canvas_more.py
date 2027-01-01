"""What an assistant can do on a canvas beyond the first batch: copy cards (links and group along), run a group or
everything not made yet, and stop the cards' own jobs.

Written through canvas_ops like every other write (follow, change_worked, step), so the pages hear each step, the
sentence takes it back whole, and the user's cards are left as they are. The routes and their shapes are registered in
canvas.py (CANVAS_OPERATIONS, canvas_schema, and the two forwarding lines in call).
"""
from __future__ import annotations

import asyncio

# name: (method, path, summary). Added to canvas.CANVAS_OPERATIONS.
OPERATIONS = {
    'copy': ('POST', '/canvases/{id}/copy', 'Copy cards. Each copy keeps the card\'s picture or current version, text and settings, the links between the copied cards, the links into them from other cards with the text and prompt enhance cards that hold their prompts copied along (listed in cards too), and a group copied whole; the originals stay as they are.'),
    'run_set': ('POST', '/canvases/{id}/run-set', 'Run a group or all not made. A group (segment) or every card that has made nothing yet, at the revision read; cards that cannot run are listed as skipped.'),
    'stop': ('POST', '/canvases/{id}/stop', 'Stop cards. Cancels the jobs and joins under way for these cards; cards not being made are left, what was made stays.'),
    'tidy': ('POST', '/canvases/{id}/tidy', 'Tidy cards. The open page lays out all cards, or only the ones named, in a clear grid by groups and links; only places change, and the sentence takes it back whole. Fails when no page is open.'),
    'act': ('POST', '/canvases/{id}/act', 'Page actions. words: the user\'s, to find one; others: the rest by name, whose id as words tells all; do, args: the page does it as their click would. who "ask": they see it coming and can cancel.'),
    'look': ('POST', '/canvases/{id}/look', 'See cards. The current picture of one to four cards, or a sheet of up to eight frames for a video; nothing is changed.'),
}
CAPABILITIES_ZH = {
    ('POST', '/canvases/{id}/copy'): '复制卡片：副本带着原卡的画面或当前版本、文字和设置，复制卡片之间的连线、其他卡片连进来的线（写着提示词的文字卡和提示词增强卡会一起复制），以及整组复制时的组；原卡不动',
    ('POST', '/canvases/{id}/run-set'): '按读到的修订号运行一组，或运行所有还没做出来的卡片；不能运行的卡片列在 skipped 里',
    ('POST', '/canvases/{id}/tidy'): '整理卡片：由打开着的页面排版，全部卡片或只整理指定的；只改位置，整句撤销能一起退回；没有页面打开时做不到',
    ('POST', '/canvases/{id}/act'): '给 words（用户的原话）时查页面上有哪些能做的操作、要什么参数；给 do 时让用户写这句话的那个页面做这件事，和用户自己点一样；录音这类会先让用户看见并可取消，回答做成、被取消还是做不了',
    ('POST', '/canvases/{id}/look'): '看 1 到 4 张卡片当前版本的画面：图片给一张图，视频给最多 8 帧的带时间图；只看当前版本，不接受文件路径',
    ('POST', '/canvases/{id}/stop'): '停止这些卡片正在做的任务；没在做的卡片不动，已经做好的留着',
}
TOOLS = dict(act='freevideo_canvas_act', tidy='freevideo_canvas_tidy', copy='freevideo_canvas_copy', run_set='freevideo_canvas_run_set', stop='freevideo_canvas_stop', look='freevideo_canvas_look')
CARDS_MOST = 1000       # cards one request names, adds or copies (canvas_ops.ADD_MOST)
KEPT_OUT = ('script', 'segment')       # belong to a segment, which a copy makes only when the whole group is copied
KEPT = ('title', 'text', 'ref', 'settings', 'natural')
# Cards a run makes something of; "not made yet" is among these (a card with no version of its own).
MAKES = ('shot', 'image', 'join')
UNFINISHED_MOST = CARDS_MOST


def schema(name):
    from .schema import REF, array, enum, number, obj, string
    from .canvas import ID_PATTERN, SAY_MOST
    identity = string(64, pattern=ID_PATTERN)
    revision = number(0, integer=True)
    key = {k: v for k, v in REF.items() if k != 'description'}
    say = string(SAY_MOST)
    if name == 'copy':
        return obj(dict(revision=revision, cards=array(identity, 1, CARDS_MOST), keep_inputs={'type': 'boolean', 'description': 'also copy the links into the copied cards from cards that are not copied (default true)'},
                        say=say, ref=key), ('revision', 'cards'))
    if name == 'run_set':
        return obj(dict(revision=revision, which=enum(('segment', 'unfinished')), segment=identity, say=say, ref=key), ('revision', 'which'))
    if name == 'stop':
        return obj(dict(cards=array(identity, 1, CARDS_MOST), say=say, ref=key), ('cards',))
    if name == 'act':
        return obj(dict(words={'type': 'string'}, do={'type': 'string'}, args={'type': 'object'}, say=say, ref=key))
    if name == 'tidy':
        return obj(dict(cards=array(identity, 1, CARDS_MOST), say=say))
    if name == 'look':
        return obj(dict(cards=array(identity, 1, 4), frames=number(1, 8, integer=True)), ('cards',))
    raise KeyError(name)


def _invalid(path, message):
    from ..canvas_store import CanvasError
    return CanvasError('invalid', message, path=path)


def _wanted(document, cards):
    """The cards asked for, each once, all on the canvas."""
    if not isinstance(cards, list) or not cards or len(set(map(str, cards))) != len(cards):
        raise _invalid('/cards', 'cards on this canvas, each once')
    missing = [card for card in cards if not isinstance(card, str) or card not in document['cards']]
    if missing:
        raise _invalid('/cards', 'cards on this canvas; not found: ' + ', '.join(str(card)[:64] for card in missing[:8]))
    return list(cards)


# Copy ---------------------------------------------------------------------------------------------------------
def _words(document, wanted):
    """The text and prompt enhance cards not asked for that hold the prompts of the cards copied, through an enhance card on
    the way: what is written for a node goes into them, so a copy gets its own (as the page's, clipboard/copy.ts)."""
    cards, found = document['cards'], []
    # Asked again under its key, a card copied then may be gone by now.
    reached = [card for card in wanted if card in cards and cards[card]['type'] not in ('text', 'enhance')]
    links = sorted(document['links'].values(), key=lambda row: row['id'])
    for end in reached:
        for link in links:
            source = link['from']['card']
            if link['to']['card'] != end or link.get('use') != 'prompt' or source in reached or cards.get(source, {}).get('type') not in ('text', 'enhance'):
                continue
            reached.append(source)
            if source not in wanted:
                found.append(source)
    return found


def _copy_plan(document, wanted, stored, keep_inputs):
    """What a copy makes, from the document as it stands: {names: old -> new card id, links: [link rows], groups: [(id, title,
    cards)]}. The ids follow from the request's key, so asking again names the same ones."""
    from ..canvas_ops import made_id
    names = {old: made_id('a', stored, 'copy', old) for old in [*wanted, *(_words(document, wanted) if keep_inputs else ())]}
    links = []
    for link in sorted(document['links'].values(), key=lambda row: row['id']):
        end, source = link['to']['card'], link['from']['card']
        if end not in names or (source not in names and not keep_inputs):
            continue
        fields = {name: _clone(value) for name, value in link.items() if name not in ('id', 'from', 'to')}
        links.append(dict(fields, id=made_id('l', stored, 'copy', link['id']),
                          **{'from': dict(card=names.get(source, source), port=link['from'].get('port', 'out'))},
                          to=dict(card=names[end], port=link['to'].get('port', link.get('use')))))
    groups = []
    for segment in document['segments']:
        members = [c for c in segment['cards'] if c in document['cards']]
        if members and set(members) <= set(wanted):
            groups.append((made_id('s', stored, 'copy', segment['id']), segment.get('title'), [names[c] for c in members]))
    return dict(names=names, links=links, groups=groups)


def copy_cards(ops, canvas, revision, key, cards, *, by, keep_inputs=True):
    """Copy `cards` as one change, as the page's own Duplicate does (app/src/clipboard/copy.ts): type, what the card
    shows (its current version becomes the copy's only one), title, text, settings and size, and their places from one
    another, moved together to where no card lies. The links between the copied cards with their uses, the links into
    them from other cards (keep_inputs) with the cards that hold their prompts copied along, and a group whose every card is
    copied. A script card or a segment is left out
    on its own (it belongs to its group). A film's shot is copied as a card of its own (canvas_bridge own_card). A join card's film is not copied (its copy has made nothing yet). Answers
    {cards: [{from, card}], links, segments}, and the revision."""
    from ..canvas_box import card_box
    from ..canvas_bridge import own_card
    from ..canvas_ops import free_place
    asked = dict(op='copy', cards=cards, inputs=bool(keep_inputs))
    stored = ops._request_key(key, revision, asked)

    def build(document):
        wanted = _wanted(document, cards)
        out = [card for card in wanted if document['cards'][card]['type'] in KEPT_OUT]
        if out:
            raise _invalid('/cards', 'cards that can be copied on their own (not script or segment cards); copy the whole group instead: ' + ', '.join(out[:8]))
        plan = _copy_plan(document, wanted, stored, keep_inputs)
        names = plan['names']
        wanted = list(names)
        boxes = {old: card_box(document['cards'][old]) for old in wanted}
        left, top = min(box['x'] for box in boxes.values()), min(box['y'] for box in boxes.values())
        size = dict(w=max(box['x'] + box['w'] for box in boxes.values()) - left, h=max(box['y'] + box['h'] for box in boxes.values()) - top)
        anchor = max(wanted, key=lambda old: boxes[old]['x'] + boxes[old]['w'])
        place = free_place(document, size, anchor)
        operations = []
        for old in wanted:
            card = document['cards'][old]
            made = dict(id=names[old], type=card['type'], rect=dict(x=place['x'] + boxes[old]['x'] - left, y=place['y'] + boxes[old]['y'] - top,
                                                                   **{n: card['rect'][n] for n in ('w', 'h') if n in card.get('rect', {})}))
            for field in KEPT:
                if card.get(field) is not None:
                    made[field] = _clone(card[field])
            if isinstance(made.get('settings'), dict) and 'joined' in made['settings']:
                made['settings'].pop('joined')
            if isinstance((made.get('settings') or {}).get('enhance'), dict):
                made['settings']['enhance'].pop('job', None)     # the rewrite under way is the original's
                # What it was written from is noted by card: the copies of those cards.
                for state in (made['settings']['enhance'], made['settings']['enhance'].get('before')):
                    if isinstance(state, dict) and isinstance(state.get('marks'), dict):
                        state['marks'] = {names.get(source, source): mark for source, mark in state['marks'].items()}
            if isinstance((made.get('settings') or {}).get('wants_from'), str):     # so is the picture a shot was made from
                made['settings']['wants_from'] = names.get(made['settings']['wants_from'], made['settings']['wants_from'])
            current = next((v for v in card.get('versions') or () if v.get('id') == card.get('current')), None)
            if current is not None:
                made['versions'], made['current'] = [dict(current)], current['id']
            operations.append(dict(op='add', card=own_card(made)))
        operations.extend(dict(op='link', link=made) for made in plan['links'])
        operations.extend(dict(op='group', segment=dict(id=name, title=title, cards=members)) for name, title, members in plan['groups'])
        return operations
    answer = ops._worked_out(canvas, revision, stored, by, build)
    # Asked again, the same ids come out of the originals, which a copy leaves as they were.
    plan = _copy_plan(ops.document(canvas)['document'], [card for card in cards if isinstance(card, str)], stored, keep_inputs)
    return dict(answer, cards=[dict({'from': old}, card=new) for old, new in plan['names'].items()],
                links=[row['id'] for row in plan['links']], segments=[name for name, _, _ in plan['groups']])


def _clone(value):
    import copy
    return copy.deepcopy(value)


# Run a group or all that is not made yet ------------------------------------------------------------------------
STOPPED = ('failed', 'cancelled', 'missing')       # a version in one of these has made nothing


def unfinished(ops, canvas, document, segment=None):
    """(the cards a run would make something of that have made nothing, how many more there were than are given).
    A shot or picture with no version, or only stopped or failed ones; a join card whose film is not of its videos now.
    Not locked cards that are being made already. Within `segment` when given."""
    from ..canvas_join import film_of
    if segment is not None:
        group = next((s for s in document['segments'] if s['id'] == segment), None)
        if group is None:
            raise _invalid('/segment', 'a segment on this canvas')
        members = [c for c in group['cards'] if c in document['cards']]
    else:
        members = list(document['cards'])
    runnable = [c for c in members if document['cards'][c]['type'] in MAKES and not document['cards'][c].get('locked')]
    refs = {v['ref'] for c in runnable for v in document['cards'][c].get('versions') or () if isinstance(v.get('ref'), str)}
    views = (ops.canvases.resolve(refs) or {}) if refs else {}
    found = []
    for card in runnable:
        if document['cards'][card]['type'] == 'join':
            if film_of(ops.canvases, document, card) is None:
                found.append(card)
            continue
        versions = document['cards'][card].get('versions') or ()
        if all(isinstance(v.get('ref'), str) and (views.get(v['ref']) or {}).get('state') in STOPPED for v in versions):
            found.append(card)
    return found[:UNFINISHED_MOST], max(0, len(found) - UNFINISHED_MOST)


def replay_of(ops, canvas, document, key, by):
    """The answer of a run this key already made, or None. Its cards have versions now, so the cards it ran cannot be
    worked out again: the run layer and the joins know the key."""
    runner = ops.runner
    earlier = runner is not None and runner.earlier_run(key)
    asked = [c for c, row in document['cards'].items() if row['type'] == 'join' and ops.joins.asked(canvas, [c], key)]
    if not earlier and not asked:
        return None
    base = ops.run_again(canvas, key, by=by) if earlier else dict(revision=ops.store.get(canvas)['revision'], runs=[], skipped=[])
    return dict(base, joins=[ops.joins.start(canvas, card, key, by=by) for card in asked]) if asked else base


def run_set(ops, canvas, revision, key, which, segment, *, by, sentence=None):
    """Run a group, or every card not made yet. A group is run as the page runs it (scope segment); the others are the
    cards with no version of their own (or only stopped ones) and the join cards whose film is not of their videos now,
    run together. The same request again is its first answer. `sentence`: CanvasOps.run."""
    document = ops.document(canvas)['document']
    again = replay_of(ops, canvas, document, key, by)
    if again is not None:
        return again
    if which == 'segment':
        if segment is None:
            raise _invalid('/segment', 'the segment to run')
        if not any(s['id'] == segment for s in document['segments']):
            raise _invalid('/segment', 'a segment on this canvas')
        return ops.run(canvas, revision, key, [segment], 'segment', by=by, sentence=sentence)
    cards, more = unfinished(ops, canvas, document, segment)
    if not cards:
        raise _invalid('/which', 'a canvas with a card that has made nothing yet; every card has a version or cannot run')
    return dict(ops.run(canvas, revision, key, cards, 'card', by=by, sentence=sentence), **({'not_run': more} if more else {}))


# Stop ---------------------------------------------------------------------------------------------------------
def jobs_of(document, cards):
    """{card: [job ids]} of what each card has under way: its version refs that name a job, the job writing a prompt
    enhance card's words, and the runs it shows without a version."""
    from ..canvas_ops import rewrite_of
    from ..canvas_store import running_jobs
    rows = {}
    for card in cards:
        refs = [version.get('ref') for version in (document['cards'][card].get('versions') or ())] + [document['cards'][card].get('ref')]
        refs.append(rewrite_of(document['cards'][card]) if document['cards'][card]['type'] == 'enhance' else None)
        rows[card] = [ref[4:] for ref in refs if isinstance(ref, str) and ref.startswith('job:')] + running_jobs(document['cards'][card])
    return rows


def stop_cards(ops, canvas, cards):
    """Cancel the jobs of these cards that are not over, and the joins that are waiting or being made. Answers
    {stopped: [cards], left: [cards], revision}. A card with nothing under way, or one that was already made, is left;
    nothing is written to the canvas."""
    found = ops.document(canvas)
    wanted = _wanted(found['document'], cards)
    rows = jobs_of(found['document'], wanted)
    cancelled = set(ops._cancel({job for jobs in rows.values() for job in jobs}))
    joined = set(ops.joins.stop_cards(canvas, wanted))
    stopped = [card for card in wanted if cancelled & set(rows[card]) or card in joined]
    return dict(revision=found['revision'], stopped=stopped, left=[card for card in wanted if card not in stopped])


# One request --------------------------------------------------------------------------------------------------
async def call(ops, operation, canvas, value, key, by, *, said, turn, sentence=lambda: None):
    """The route's work for `operation`, with its step told to the open pages like every other."""
    from ..canvas_store import CanvasError
    from .canvas import hands_off, problem
    revision = value.pop('revision', None)
    say = said(value.pop('say', None))
    code = lambda error: problem(error).code if isinstance(error, CanvasError) else 'failed'
    if operation == 'tidy':
        from . import canvas_tidy
        cards = [c for c in value.get('cards') or () if isinstance(c, str)]
        end = ops.step(canvas, 'tidy', [dict(do='tidy', **({'cards': cards} if cards else {}))], turn=turn, say=say)
        try:
            answer = await asyncio.to_thread(canvas_tidy.tidies(ops).ask, canvas, turn, by, cards, end.n, end.pointer)
        except BaseException as error:
            end('refused', code=code(error))
            raise
        end('done', revision=answer['revision'])
        return answer
    if operation == 'act':
        from . import canvas_acts
        if 'do' not in value:
            return canvas_acts.found(value.get('words'))
        return await asyncio.to_thread(canvas_acts.acts(ops).ask, canvas, turn, by, value['do'], value.get('args') or {})
    if operation == 'look':
        from . import canvas_look
        return await asyncio.to_thread(canvas_look.look, ops, canvas, value.get('cards'), value.get('frames'))
    if operation == 'stop':
        end = ops.step(canvas, 'stop', [dict(do='stop', cards=[c for c in value['cards'] if isinstance(c, str)][:200])], turn=turn, say=say)
        try:
            answer = await asyncio.to_thread(stop_cards, ops, canvas, value['cards'])
        except BaseException as error:
            end('refused', code=code(error))
            raise
        end('done', revision=answer['revision'])
        return answer
    acts = [dict(do='copy', cards=[c for c in value.get('cards', ()) if isinstance(c, str)][:200])] if operation == 'copy' else [dict(do='run', **(
        {'segment': value['segment']} if isinstance(value.get('segment'), str) else {}))]
    end = ops.step(canvas, operation, acts, turn=turn, say=say)
    follow = lambda send: asyncio.to_thread(ops.follow, canvas, revision, lambda changes: any(
        set(value.get('cards') or ()) & set(row['cards']) for row in changes if row['by'] != 'server') if operation == 'copy' else True, send)
    try:
        if operation == 'run_set':
            # What the person has in hand is left until they let go, as for every other run.
            held = None if value['which'] == 'segment' else set((await asyncio.to_thread(
                lambda: unfinished(ops, canvas, ops.document(canvas)['document'], value.get('segment'))))[0])
            await hands_off(ops, canvas, held)
        if operation == 'copy':
            answer = await follow(lambda at: copy_cards(ops, canvas, at, key, value['cards'], by=by, keep_inputs=value.get('keep_inputs', True)))
        else:
            answer = await follow(lambda at: run_set(ops, canvas, at, key, value['which'], value.get('segment'), by=by, sentence=sentence()))
    except BaseException as error:
        end('refused', code=code(error))
        raise
    shown = [dict(do='add', card=row['card']) for row in answer.get('cards', ())] if operation == 'copy' else None
    end('done', **({'acts': shown} if shown else {}), revision=answer.get('revision'))
    return answer
