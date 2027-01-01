"""A question a card asks the person's own assistant while it makes something, and the answer that goes back to that card.

An assistant that is connected waits for the person's words (freevideo_wait, GET /inbox): that wait, or its wait for a task, ends
with the question and its pictures, and it answers with freevideo_card_answer. Nothing else is started, connected or kept: questions
live in memory and go with the engine. One is given at a time, in their order, to one assistant; only that one can answer it, and
until it has, nothing it asks to have changed is done (routes.py). What comes back is checked and is words and numbers, no more.

    agent = agent_ask.ask(dict(canvas='…', id='…', title='Edit video'), stopped)
    if agent is None: …                                   # none is connected
    found = agent('Which thing is meant by: …', ['freevideo/a.png'], schema={…})     # a dict, or None with agent.why

Called on a worker thread, never on the event loop.
"""
import io
import json
import secrets
import threading
import time

PICKED_UP = 30              # how long a connected assistant that is at something else may leave a question lying
SECONDS, LEAST, MOST = 300, 30, 900     # for the answer, once it has it
PICTURES, SIDE = 8, 1024
TEXT, SAID, TITLE, SCHEMA = 8000, 300, 80, 8000     # characters
TOLD = 3                    # times one question is given to an assistant that waits on without answering
KEPT = 60                   # seconds an ended question is known: an answer under way is told that it is over
SUFFIXES = ('.png', '.jpg', '.jpeg', '.webp')
OVER = ('done', 'failed', 'stopped')


class Refused(ValueError):
    """An answer that is not taken: `code` is 'over' (nobody waits for it any more) or 'wrong', with what is wrong."""
    def __init__(self, code, said=''):
        super().__init__(said or code)
        self.code = code


def _plain(text, most):
    from .plugin_registry import plain_text
    lines = str(text)[:most * 2].replace('\r\n', '\n').split('\n')
    return '\n'.join(map(plain_text, lines)).strip()[:most]


def _cleaned(value):
    if isinstance(value, str):
        return _plain(value, TEXT)
    if isinstance(value, list):
        return [_cleaned(one) for one in value]
    return {key: _cleaned(one) for key, one in value.items()} if isinstance(value, dict) else value


def _share(number):
    return type(number) in (int, float) and 0 <= number <= 1


def place_of(value, pictures):
    """Where in a picture something is, as an assistant gives it: {picture, at?, box: [left, top, width, height] | point: [x, y]},
    in shares of the picture. Refused when it is anything else."""
    form = 'place is {"picture": 0, "box": [left, top, width, height]} or {"picture": 0, "point": [x, y]}, each from 0 to 1'
    if not isinstance(value, dict) or set(value) - {'picture', 'at', 'box', 'point'} or ('box' in value) == ('point' in value):
        raise Refused('wrong', form)
    row, kind = value.get('box', value.get('point')), 'box' if 'box' in value else 'point'
    if not isinstance(row, list) or len(row) != (4 if kind == 'box' else 2) or not all(map(_share, row)):
        raise Refused('wrong', form)
    if kind == 'box' and (min(row[2:]) <= 0 or row[0] + row[2] > 1.001 or row[1] + row[3] > 1.001):
        raise Refused('wrong', 'the box has to lie inside the picture')
    number = value.get('picture', 0)
    if type(number) is not int or not 0 <= number < max(1, pictures):
        raise Refused('wrong', 'picture is the number of one of the pictures, from 0')
    at = value.get('at')
    if at is not None and (type(at) not in (int, float) or not 0 <= at < 10**6):
        raise Refused('wrong', 'at is in seconds')
    return {'picture': number, kind: row, **({} if at is None else {'at': at})}


def _schema(value):
    """The form of an answer, one the check understands (builtin_director): a mistake in it is its maker's, not the assistant's."""
    from .agent import builtin_director as director
    if not isinstance(value, dict) or value.get('type') != 'object' or len(json.dumps(value, ensure_ascii=False)) > SCHEMA:
        raise ValueError('schema is a JSON schema of an object, at most %d characters' % SCHEMA)
    known = {'type', 'properties', 'required', 'additionalProperties', 'items', 'enum', 'const', 'oneOf', 'minimum', 'maximum',
             'minLength', 'maxLength', 'minItems', 'maxItems', 'description', 'title'}

    def look(one):
        if not isinstance(one, dict) or set(one) - known:
            raise ValueError('schema: only %s' % ', '.join(sorted(known)))
        for under in (*(one.get('properties') or {}).values(), *(one.get('oneOf') or ()), *([one['items']] if 'items' in one else ())):
            look(under)
    look(value)
    return value, director


def picture(name):
    """A JPEG of the picture `name` in the input folder, at most SIDE a side. ValueError for anything that is not one there."""
    from . import picture_size
    from .picture_open import open_picture
    from .plugin_node_queue import _resolve_input
    path = _resolve_input('input:%s' % name, dict(accept=SUFFIXES)) if isinstance(name, str) else None
    if path is None:
        raise ValueError('a picture is the name of a file in the input folder')
    try:
        with open_picture(path) as image:
            from PIL import ImageOps
            image = picture_size.shrink(ImageOps.exif_transpose(image).convert('RGB'), SIDE)
            out = io.BytesIO()
            image.save(out, format='JPEG', quality=90)
    except (OSError, SyntaxError) as error:
        raise ValueError('a picture of the question cannot be opened') from error
    return out.getvalue()


class _Question:
    def __init__(self, card, text, pictures, schema, seconds):
        self.id, self.card, self.text, self.pictures = 'q' + secrets.token_hex(12), card, text, pictures
        self.schema, self.seconds = schema, seconds
        self.state, self.why, self.said, self.answer = 'waiting', None, None, None
        self.turn = self.until = self.client = self.ended = None
        self.told = 0


class Board:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._changed = threading.Condition()
        self._rows = {}
        self._link, self._wake = lambda: None, lambda: None

    def join(self, link, wake):
        """routes.py: who is connected ({connected, listening, name, reason}), and what makes the waits look again."""
        self._link, self._wake = link, wake

    def connected(self):
        found = self._link()
        if not found or not found.get('connected'):
            return None
        return dict(name=_plain(found.get('name') or '', TITLE) or 'Agent', ready=bool(found.get('listening')))

    # ---- the card's side
    def put(self, card, text, pictures=(), schema=None, seconds=SECONDS):
        row = _Question(card, text, list(pictures), schema, min(MOST, max(LEAST, seconds)))
        with self._changed:
            self._rows[row.id] = row
        self.look()
        self._wake()
        return row

    def stop(self, row):
        with self._changed:
            self._end(row, 'stopped')
        self.look()
        self._wake()        # the next one in line is given

    def wait(self, row, seconds):
        """What it has come to, after at most `seconds` and as soon as it changes."""
        with self._changed:
            before = row.state
            if before not in OVER:
                self._changed.wait_for(lambda: row.state != before, seconds)
        self.look()
        return row.state

    def _end(self, row, state, why=None, said=None, answer=None):      # the lock is held
        if row.state in OVER:
            return
        row.state, row.why, row.said, row.answer, row.ended = state, why, said, answer, self.clock()
        row.pictures, row.text = [], ''
        self._changed.notify_all()

    def look(self):
        """Ends what nobody will answer any more; the one whose turn it is, or None."""
        link = self._link() or {}
        now = self.clock()
        with self._changed:
            for key in [key for key, row in self._rows.items() if row.ended is not None and now - row.ended > KEPT]:
                del self._rows[key]
            for row in list(self._rows.values()):
                if row.state in OVER:
                    continue
                if row.turn is None:
                    row.turn = now
                # Thinking for a long time over a picture, it makes no call and may count as gone: then only the person's own
                # Disconnect is taken for that.
                if row.state == 'waiting' and not link.get('connected') or link.get('reason') == 'user':
                    self._end(row, 'failed', 'away')
                elif row.state == 'waiting' and now - row.turn >= PICKED_UP:
                    self._end(row, 'failed', 'busy')
                elif row.state == 'working' and now >= row.until:
                    self._end(row, 'failed', 'late')
                else:
                    return row
        return None

    # ---- the assistant's side
    def offers(self):
        """Whether a wait has one to take."""
        row = self.look()
        return row is not None and row.state == 'waiting'

    def take(self, client):
        """The question for this assistant, as it is given it, or None. One it has and waits on without answering is given again."""
        while (row := self.look()) is not None:
            with self._changed:
                if row.state == 'waiting':
                    row.state, row.client, row.until = 'working', client, self.clock() + row.seconds
                    self._changed.notify_all()
                elif row.state != 'working' or row.client != client:
                    return None
                row.told += 1
                if row.told > TOLD:
                    self._end(row, 'failed', 'late')
                    continue
                return dict(id=row.id, card=dict(title=row.card.get('title') or ''), asks=row.text, pictures=[dict(n=n) for n in range(len(row.pictures))],
                            seconds=max(1, round(row.until - self.clock())), **(dict(answer_as=row.schema) if row.schema else {}))
        return None

    def held(self, client):
        """The question this assistant has and has not answered, or None."""
        row = self.look()
        return row.id if row is not None and row.state == 'working' and row.client == client else None

    def _mine(self, identity, client):      # the lock is held
        row = self._rows.get(identity)
        if row is None or row.state != 'working' or row.client != client:
            raise Refused('over')
        return row

    def shown(self, identity, client, number):
        self.look()
        with self._changed:
            row = self._mine(identity, client)
            if not 0 <= number < len(row.pictures):
                raise Refused('wrong', 'no such picture')
            return row.pictures[number]

    def answered(self, identity, client, given):
        """Takes {text?, place?, value?, declined?}; Refused when it is over or not in the form that was asked for."""
        self.look()
        with self._changed:
            row = self._mine(identity, client)
            if given.get('declined') is not None:
                self._end(row, 'failed', 'declined', said=_plain(given['declined'], SAID) or None)
            elif row.schema is not None:
                from .agent import builtin_director as director
                try:
                    value = director._checked(given.get('value', given.get('text')), row.schema)
                except (ValueError, OverflowError, RecursionError) as error:
                    raise Refused('wrong', 'value has to be in the form of answer_as: ' + str(error)[:SAID]) from None
                self._end(row, 'done', answer=_cleaned(value))
            else:
                text = _plain(given.get('text') or '', TEXT)
                if not text:
                    raise Refused('wrong', 'text is your answer in words')
                place = place_of(given['place'], len(row.pictures)) if given.get('place') is not None else None
                self._end(row, 'done', answer=dict(text=text, **({} if place is None else dict(place=place))))
        self._wake()

    def shown_to_page(self):
        """[{card, state}] of what is asked now, for the page: nothing of the question."""
        self.look()
        with self._changed:
            return [dict(card=row.card, state=row.state) for row in self._rows.values() if row.state not in OVER]


BOARD = Board()


def connected():
    """{'name': 'Claude Code', 'ready': whether it waits now} of the assistant that is connected, or None."""
    return BOARD.connected()


class Ask:
    """Asks one question after another of the card. None when there was no answer: `why` is 'away', 'busy', 'late' or 'declined'
    (then `said` is its sentence, if it gave one)."""
    def __init__(self, card, stopped, seconds, said, board):
        self.card, self.stopped, self.seconds, self.tell, self.board = card, stopped or (lambda: False), seconds, said or (lambda state: None), board
        self.why = self.said = None

    def __call__(self, text, pictures=(), *, schema=None, max_tokens=None):
        from .agent.builtin_director import QuestionCancelled
        self.why = self.said = None
        pictures = list(pictures or ())
        if not isinstance(text, str) or not text.strip() or len(text) > TEXT:
            raise ValueError('a question has 1 to %d characters' % TEXT)
        if len(pictures) > PICTURES:
            raise ValueError('at most %d pictures go with a question' % PICTURES)
        if schema is not None:
            _schema(schema)
        seen = [picture(name) for name in pictures]
        if self.stopped():
            raise QuestionCancelled
        row, state = self.board.put(self.card, text, seen, schema, self.seconds), 'waiting'
        try:
            self.tell(state)        # also when it is taken before anybody has looked
            while True:
                if row.state != state:
                    state = row.state
                    if state in ('waiting', 'working'):
                        self.tell(state)
                if state in OVER:
                    break
                if self.stopped():
                    raise QuestionCancelled
                self.board.wait(row, .5)
        finally:
            self.board.stop(row)        # nothing when it is over already
        if state == 'stopped':
            raise QuestionCancelled
        self.why, self.said = row.why, row.said
        return row.answer


def ask(card, stopped=None, *, seconds=SECONDS, said=None):
    """What `card` ({canvas?, id?, title?}) asks the person's assistant with, or None when none is connected. `stopped()`: the person
    stopped the card (QuestionCancelled then); `said('waiting' | 'working')`: how far a question is."""
    if connected() is None:
        return None
    card = {key: _plain(card[key], TITLE) for key in ('canvas', 'id', 'title') if isinstance((card or {}).get(key), str)}
    return Ask(card, stopped, seconds, said, BOARD)
