"""What the page can do, for an assistant: found by the user's words, done by the page itself.

web/page_actions.json is the one list of it: the page's keys, menus and commands call the same functions. An assistant
looks an action up (`actions`) and asks for it (`act`); the page on which the user wrote the sentence hears
{type: 'act', act, do, args} and answers POST .../canvases/{id}/acts/{act} with how it ended. No other page is asked, not
one of the same person in another tab either.

`ai` says who may: `do` at once; `ask`: the person sees it coming on the page and can take it back; `never`: only the
person. An action without it, or not in the list, is `never`. What the person took back is not asked again for the same
sentence.

`takes` says what an action has to be told: `cards`; `card`, or what card in words before it (`empty audio card`); `text`, one
line; or a choice of words, `left|right|top`. One with a question mark after it may be left out; what the action then
does stands in its `about`, and one that deletes or changes never takes that for every card. `about` is half a sentence on
what the name alone does not say. `beside`: also while another goes on, which it ends or pauses, but not twice at once.

What the page changes for such a request carries its number (`act` in the change it sends): it is then a change of that
sentence, taken back with the rest of it. A number is good for the page and the canvas it was given to, while the action
goes on and ACT_AFTER seconds more; with any other, the change is the person's own.
"""
from __future__ import annotations

import json
import logging
import re
import secrets
import threading
import time
import unicodedata
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path

TABLE = Path(__file__).resolve().parents[2] / 'web' / 'page_actions.json'
ACT_WAIT = 90.0             # seconds an action has: a recording with its countdown, its 30 seconds and its upload
ACT_AFTER = 60.0            # seconds its number still counts for changes the page writes when it is over
PAGES_KEPT = 500            # sentences whose page is remembered
FOUND_MOST = 8              # actions in one answer with all there is to know of them
SAID_MOST = 40              # and while they are no more than this, what each does as well
NAMED_MOST = 200            # and of the others the names: people say a thing in more ways than any list of words has
WORDS_MOST = 200
CARDS_MOST = 50
TEXT_MOST = 200             # characters of one line told to an action: a card's name, words to look for
WHY = re.compile(r'^[a-z_]{1,40}$')
ID = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
# What the assistant is told besides the page's own word for it.
NEXT = {
    'cancelled': 'The user took it back. Do not ask for it again for this message.',
    'never': 'Only the user does this: tell them its name on the page.',
    'no_page': 'The page the user wrote on is closed or not in front. Finish the rest and tell them what is left to do there.',
    'nothing_to_play': 'These cards have no finished video or sound, or the browser did not let the page play: the user can press the card.',
    'already_saving': 'The recording had already ended: its sound is being put on the card.',
    'kept_for_the_user': 'The user began this recording: it has stopped, and its sound is kept where it was recorded for. Take it out there only when they asked for that.',
    'clipboard_not_allowed': 'The browser did not let the page copy: give the user the words in your answer.',
    'microphone_not_allowed': 'The browser does not let the page record. Tell the user to press Record on the card.',
}


@lru_cache(maxsize=1)
def table():
    """{id: action}, the list as it was shipped; an entry that is not whole is left out, so it cannot be asked for."""
    try:
        rows = json.loads(TABLE.read_text(encoding='utf-8'))['actions']
    except (OSError, ValueError, KeyError, TypeError) as error:
        # Assistants find no action then: a missing file must be seen, not only its effect.
        logging.getLogger(__name__).error('[FreeVideo] The list of page actions could not be read (%s)', type(error).__name__)
        return {}
    return {row['id']: row for row in rows if isinstance(row, dict) and isinstance(row.get('id'), str) and isinstance(row.get('name'), dict)}


def may(action):
    return action.get('ai') if action.get('ai') in ('do', 'ask') else 'never'


def _bare(text):
    return re.sub(r'[^\w]+', ' ', str(text).lower()).strip()


def _fits(action, asked):
    """How well the words fit: what the action is called or people say for it, whole (3), one inside the other (2), or by
    its single words (below 1). 0: not at all."""
    best = 0
    for said in [*action['name'].values(), *(one for group in (action.get('said') or {}).values() for one in group), action['id']]:
        said = _bare(said)
        if not said:
            continue
        if said == asked:
            return 3
        if said in asked or asked in said:
            best = max(best, 2)
        else:
            words = set(said.split())
            best = max(best, .9 * len(words & set(asked.split())) / len(words))
    return best


def found(words=None):
    """The actions for these words, the best first; without words, or with none that fits, what there is. `others`: the names of
    the rest. The words are compared letter by letter, so what is meant is for the assistant to see; its id finds one whole."""
    asked = _bare((words or '')[:WORDS_MOST])
    rows = [(_fits(action, asked) if asked else 0, action) for action in table().values()]
    fitting = [row for row in rows if row[0] >= .5]
    rows = sorted(fitting or rows, key=lambda row: -row[0])
    about = lambda action: (action.get('about') or {}).get('en') or ''
    view = lambda action: dict(do=action['id'], name=action['name'], **(dict(about=about(action)) if about(action) else {}), who=may(action), takes=action.get('takes') or {})
    shown = [action for _, action in rows[:FOUND_MOST]]
    exact = bool(rows) and rows[0][0] == 3
    others = [] if exact else [action for action in table().values() if action not in shown]
    named = lambda action: action['name'].get('en') or next(iter(action['name'].values()), '')
    said = lambda action: ': '.join(filter(None, (named(action), about(action) if len(others) <= SAID_MOST else '')))
    return dict(fits=bool(fitting), actions=[view(action) for action in shown],
                others={action['id']: said(action) for action in others[:NAMED_MOST]},
                more=max(0, len(rows) - FOUND_MOST if exact else len(others) - NAMED_MOST))


def _line(value):
    """One line that reads on the page as it is: no controls, no marks that turn or hide what stands beside them, no half of a
    character, which could not be sent at all. The two joiners stay, for emoji and for Persian; alone they are nothing."""
    if not isinstance(value, str) or len(value) > TEXT_MOST:
        return False
    bare = value.replace('\u200c', '').replace('\u200d', '')
    return bool(bare.strip()) and not any(unicodedata.category(one) in ('Cc', 'Cf', 'Co', 'Cs', 'Cn', 'Zl', 'Zp') for one in bare)


def _invalid(path, message):
    from ..canvas_store import CanvasError
    return CanvasError('invalid', message, path=path)


def checked(document, action, args):
    """The arguments as the list has them, naming cards that are on this canvas; anything else is refused here."""
    takes = action.get('takes') or {}
    if not isinstance(args, dict) or set(args) - set(takes):
        raise _invalid('/args', 'only ' + (', '.join(sorted(takes)) or 'no arguments'))
    there = lambda card: isinstance(card, str) and ID.match(card) and card in document['cards']
    for name, kind in takes.items():
        value, needed = args.get(name), not kind.endswith('?')
        kind = kind.removesuffix('?')
        if value is None and not needed:
            continue
        if kind == 'cards':
            if not isinstance(value, list) or not 1 <= len(value) <= CARDS_MOST or not all(map(there, value)) or len(set(value)) != len(value):
                raise _invalid('/args/' + name, 'up to %d cards on this canvas, each once' % CARDS_MOST)
        elif '|' in kind:
            if value not in kind.split('|'):
                raise _invalid('/args/' + name, 'one of ' + ', '.join(kind.split('|')))
        elif kind.endswith('card'):
            if not there(value):
                raise _invalid('/args/' + name, 'a card on this canvas (%s)' % kind)
        elif kind == 'text':
            if not _line(value):
                raise _invalid('/args/' + name, 'one line of up to %d characters' % TEXT_MOST)
        else:
            raise _invalid('/args/' + name, 'nothing: this action cannot be asked for yet')
    return {name: value for name, value in args.items() if value is not None}


class Acts:
    """The actions under way and the page each sentence was written on, kept on the shared canvas operations."""

    def __init__(self, ops, clock=time.monotonic):
        self.ops, self.clock, self.lock = ops, clock, threading.Lock()
        self.pages, self.rows, self.taken_back = OrderedDict(), {}, set()

    def wrote(self, turn, page):
        """The user wrote sentence `turn` on `page`."""
        with self.lock:
            self.pages[turn] = page
            self.pages.move_to_end(turn)
            while len(self.pages) > PAGES_KEPT:
                old, _ = self.pages.popitem(last=False)
                self.taken_back = {row for row in self.taken_back if row[0] != old}

    def open_on(self, canvas, page):
        return any(socket.get('page') == page and not socket.closed for socket in list(self.ops.canvases.sockets.get(canvas) or ()))

    def ask(self, canvas, turn, by, identity, args):
        """Ask the page and wait for how it ended: {state: done, made?} | {state: cancelled, next} | {state: refused, why, next?}."""
        action = table().get(identity) if isinstance(identity, str) else None
        if action is None:
            raise _invalid('/do', 'an action found with words')
        refused = lambda why: dict(state='refused', why=why, **(dict(next=NEXT[why]) if why in NEXT else {}))
        if may(action) == 'never':
            return refused('never')
        args = checked(self.ops.document(canvas)['document'], action, args)
        with self.lock:
            page, taken_back = self.pages.get(turn) if turn else None, (turn, identity) in self.taken_back
        if taken_back:
            return dict(state='cancelled', next=NEXT['cancelled'])
        if page is None or not self.open_on(canvas, page):
            return refused('no_page')
        act = secrets.token_urlsafe(16)
        row = dict(canvas=canvas, turn=turn, by=by, page=page, do=identity, event=threading.Event(), result=None, until=None)
        with self.lock:
            now = self.clock()
            self.rows = {key: one for key, one in self.rows.items() if one['until'] is None or one['until'] > now}
            under_way = [one['do'] for one in self.rows.values() if one['page'] == page and one['until'] is None]
            if identity in under_way or under_way and not action.get('beside'):
                return refused('another_under_way')     # one at a time on a page: two countdowns cannot both be watched
            self.rows[act] = row
        try:
            self.ops.canvases.publish(canvas, dict(type='act', act=act, do=identity, args=args), page=page)
            row['event'].wait(ACT_WAIT)
        finally:
            with self.lock:
                result = row['result']
                # Nothing heard: what the page may still write is the person's to judge, not this sentence's.
                row['until'] = self.clock() + (ACT_AFTER if result else 0)
        if result is None:
            self._off(act, row)     # nobody waits for it any more: a permission given now must not start a recording
            return refused('no_answer')
        if result['state'] == 'cancelled':
            with self.lock:
                self.taken_back.add((turn, identity))
            return dict(state='cancelled', next=NEXT['cancelled'])
        return refused('no_page' if result['why'] == 'page_not_in_front' else result['why']) if result['state'] == 'refused' else result

    def _off(self, act, row):
        """Tell the page to end it, microphone and all, and keep nothing."""
        self.ops.canvases.publish(row['canvas'], dict(type='act', act=act, off=True), page=row['page'])

    def stopped(self, session):
        """The user stopped the assistant: what a page is at for a sentence of that conversation ends with it."""
        with self.lock:
            ended = [(act, row) for act, row in self.rows.items()
                     if row['until'] is None and not row['event'].is_set() and str(row['turn']).split('.')[0] == session]
            for _, row in ended:
                row['result'] = dict(state='cancelled')
                row['event'].set()
        for act, row in ended:
            self._off(act, row)

    def answer(self, canvas, act, body, page):
        """How it ended, from the page it was asked of; the first answer counts."""
        from ..canvas_store import CanvasError
        with self.lock:
            row = self.rows.get(act)
            if row is None or row['canvas'] != canvas or row['page'] != page:
                raise CanvasError('not_found', 'Nothing was asked of this page under this number.')
            if row['event'].is_set() or row['until'] is not None:
                raise CanvasError('idempotency_conflict', 'This was answered already, or nobody waits for it any more.')
            row['result'] = self._result(body)
            row['event'].set()
        return dict(heard=True)

    @staticmethod
    def _result(body):
        """Only what an answer can be: the page's words go to an assistant, so they are ids, numbers and fixed names."""
        state = body.get('state') if isinstance(body, dict) else None
        if state == 'cancelled':
            return dict(state=state)
        if state == 'refused':
            why = body.get('why')
            return dict(state=state, why=why if isinstance(why, str) and WHY.match(why) else 'failed')
        if state != 'done':
            raise _invalid('/state', 'done, cancelled or refused')
        made, kept = body.get('made'), {}
        card = lambda value: isinstance(value, str) and ID.match(value)
        for name, value in (made.items() if isinstance(made, dict) else ()):
            if name == 'cards' and isinstance(value, list):
                cards = [one for one in value if card(one)]
                kept[name] = cards[:CARDS_MOST]
                if len(cards) > CARDS_MOST:  # the rest is not named, but counted
                    kept['cards_total'] = len(cards)
            elif name == 'card' and card(value):
                kept[name] = value
            elif name == 'seconds' and isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < 1e6:
                kept[name] = round(value, 2)
        return dict(state=state, **(dict(made=kept) if kept else {}))

    def sentence(self, canvas, act, page):
        """(turn, by) a change of `page` belongs to for the number it carries; None: it is the person's own."""
        if not isinstance(act, str):
            return None
        with self.lock:
            row = self.rows.get(act)
            good = row is not None and row['canvas'] == canvas and row['page'] == page and (row['until'] is None or self.clock() < row['until'])
            return (row['turn'], row['by']) if good else None


def acts(ops):
    if getattr(ops, '_acts', None) is None:
        ops._acts = Acts(ops)
    return ops._acts


def page_routes(routes, guarded, reply, ops, prefix, by):
    """The page's answer: POST {prefix}/canvases/{id}/acts/{act} {state, made?, why?}."""
    import asyncio

    @routes.post(prefix + '/canvases/{id}/acts/{act}')
    @guarded(True)
    async def answer(request, body):
        return reply(await asyncio.to_thread(acts(ops).answer, request.match_info['id'], request.match_info['act'], body, by(request)))
