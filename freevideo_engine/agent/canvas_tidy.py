"""Tidy the canvas for an assistant: the page lays the cards out, the assistant only asks.

The assistant calls `tidy`; the open pages hear {type: 'tidy', turn, n, pointer, ask, cards?}, the first of them that is
on screen works out the places and answers POST .../canvases/{id}/tidy/{ask} {base_revision, ops}. Only places are taken
from that answer (ops of the form {op: 'update', id, set: {rect: {x, y}}}); the server writes them as the assistant's own
change, in the sentence it was asked for, so that taking the sentence back moves the cards back. A page's answer never
goes through the person's own change route: that would count as the person's change. With no page open, or none that
answers in TIDY_WAIT seconds, the assistant is told it cannot be done now.
"""
from __future__ import annotations

import math
import secrets
import threading

TIDY_WAIT = 5.0             # seconds the first page has to answer
TIDY_WRITTEN = 30.0         # seconds to write an answer that came in time
OPS_MOST = 2000
COORD_MOST = 1e7


def _store_error(code, message, *, path=None, cards=None):
    from ..canvas_store import CanvasError
    error = CanvasError(code, message, path=path)
    if cards is not None:
        error.cards = cards
    return error


class Tidies:
    """The asks waiting for a page, kept on the shared canvas operations."""

    def __init__(self, ops):
        self.ops, self.lock, self.waiting = ops, threading.Lock(), {}

    def ask(self, canvas, turn, by, cards, n, pointer):
        """Tell the pages and wait for the first answer: the answer {revision, moved}, or the error that ended it."""
        sockets = self.ops.canvases.sockets.get(canvas)
        if not sockets or not len(sockets):
            raise _store_error('no_page', 'The canvas is not open on a screen.')
        ask = secrets.token_hex(8)
        row = dict(turn=turn, by=by, cards=set(cards) if cards else None, event=threading.Event(), answered=False, result=None)
        with self.lock:
            self.waiting[canvas, ask] = row
        try:
            self.ops.canvases.publish(canvas, dict(type='tidy', turn=turn, n=n, pointer=pointer, ask=ask, **({'cards': list(cards)} if cards else {})))
            if not row['event'].wait(TIDY_WAIT):
                with self.lock:
                    # An answer that arrived this very moment still counts, and is being written.
                    late = row['answered']
                    row['answered'] = True
                if not late or not row['event'].wait(TIDY_WRITTEN):
                    raise _store_error('no_page', 'No open page answered in time.')
            result = row['result']
            if isinstance(result, Exception):
                raise result
            return result
        finally:
            with self.lock:
                self.waiting.pop((canvas, ask), None)

    def answer(self, canvas, ask, body, by):
        """The page's answer: only places, from the first page that answers; written as the assistant's change."""
        from .. import canvas_store
        from ..canvas_store import CanvasError
        with self.lock:
            row = self.waiting.get((canvas, ask))
        if row is None:
            raise _store_error('not_found', 'No tidy is waiting for this answer.')
        if row['answered']:
            raise _store_error('idempotency_conflict', 'A page has answered this already.')
        if not isinstance(body, dict) or isinstance(body.get('base_revision'), bool) or not isinstance(body.get('base_revision'), int):
            raise _store_error('invalid', 'the revision the places were worked out on', path='/base_revision')
        document = self.ops.document(canvas)['document']
        places = self._places(document, body.get('ops'), row['cards'])
        with self.lock:
            if row['answered']:
                raise _store_error('idempotency_conflict', 'A page has answered this already.')
            row['answered'] = True
        try:
            for card in self.ops.in_hand(canvas, set(places)):      # taken up since the page was asked: it stays where the user has it
                del places[card]
            result = dict(revision=self.ops.store.get(canvas)['revision'], moved=[])
            if places:
                canvas_store.TURN.set(row['turn'])
                operations = lambda: [dict(op='update', id=card, set=dict(rect=rect)) for card, rect in places.items()]
                done = self.ops.follow(canvas, body['base_revision'], lambda changes: any(
                    set(places) & set(change['cards']) for change in changes if change['by'] != 'server'),
                    lambda at: self.ops.change_worked(canvas, at, 'tidy.' + canvas + '.' + ask, operations(), by=row['by']))
                result = dict(revision=done['revision'], moved=sorted(places))
        except Exception as error:
            row['result'] = error
            row['event'].set()
            raise
        row['result'] = result
        row['event'].set()
        return result

    @staticmethod
    def _places(document, operations, allowed):
        """{card: its rectangle with the new x and y} from the page's ops; anything but places is refused."""
        if not isinstance(operations, list) or len(operations) > OPS_MOST:
            raise _store_error('invalid', 'a list of at most %d place changes' % OPS_MOST, path='/ops')
        places = {}
        for index, item in enumerate(operations):
            where = '/ops/%d' % index
            if not isinstance(item, dict) or set(item) != {'op', 'id', 'set'} or item['op'] != 'update':
                raise _store_error('invalid', 'a place change {op: update, id, set: {rect: {x, y}}}', path=where)
            card, values = item['id'], item['set']
            if not isinstance(card, str) or card not in document['cards'] or (allowed is not None and card not in allowed):
                raise _store_error('invalid', 'a card of this tidy', path=where + '/id')
            if card in places:
                raise _store_error('invalid', 'each card once', path=where + '/id')
            if document['cards'][card].get('locked'):
                raise _store_error('invalid', 'a card that is not locked', path=where + '/id')
            if not isinstance(values, dict) or set(values) != {'rect'} or not isinstance(values['rect'], dict) or set(values['rect']) != {'x', 'y'}:
                raise _store_error('invalid', 'only the place of a card: set {rect: {x, y}}', path=where + '/set')
            rect = dict(document['cards'][card].get('rect') or {})
            for axis in ('x', 'y'):
                value = values['rect'][axis]
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or abs(value) > COORD_MOST:
                    raise _store_error('invalid', 'a number', path=where + '/set/rect/' + axis)
                rect[axis] = value
            places[card] = rect
        return places


def tidies(ops):
    if getattr(ops, '_tidies', None) is None:
        ops._tidies = Tidies(ops)
    return ops._tidies


def page_routes(routes, guarded, reply, ops, prefix, by):
    """The page's answer: POST {prefix}/canvases/{id}/tidy/{ask} {base_revision, ops}."""
    import asyncio

    @routes.post(prefix + '/canvases/{id}/tidy/{ask}')
    @guarded(True)
    async def answer(request, body):
        return reply(await asyncio.to_thread(tidies(ops).answer, request.match_info['id'], request.match_info['ask'], body, by(request)))
