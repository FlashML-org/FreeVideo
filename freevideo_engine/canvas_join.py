"""Joining the videos of a join card for an assistant: asked for at once, made when the last of its videos is finished.

The page joins what is ready when the person presses Join (app/src/join/run.ts); an assistant asks for the join together
with the videos it is still making. The result is what the page makes: a new shot card to the right with the joined work,
or the next version on that card when it was joined before, and `settings.joined` on the join card. Kept in memory only: after a restart an unfinished join is asked for again."""
import hashlib
import json
import logging
import threading

from . import canvas_store
from .canvas_store import CanvasError

log = logging.getLogger(__name__)
EVERY = 1.0                 # seconds between looks at videos still being made
ACTIVE = ('waiting', 'queued', 'running')
VIDEO_FILE = ('.mp4', '.mov', '.webm', '.mkv', '.m4v')


def clips_of(document, card):
    """The links into a join card in the order they play (app/src/join/model.ts clipsOf)."""
    links = [link for link in document['links'].values() if link['use'] == 'clip' and link['to']['card'] == card]
    return sorted(links, key=lambda link: (link['order'], link['id']))


def ref_of(card):
    versions = (card or {}).get('versions') or ()
    current = next((version for version in versions if version['id'] == card.get('current')), versions[-1] if versions else {})
    return current.get('ref') or (card or {}).get('ref') or ''


def source_of(ref, view):
    """What video_concat joins for one card, or None while it has no video (model.ts sourceOf)."""
    if (view or {}).get('state') not in (None, 'done'):
        return None
    if ref.startswith('job:'):
        ref = (view or {}).get('work') or ''
    if ref.startswith('work:'):
        return dict(work=ref[5:])
    if ref.startswith('input:') and ref.lower().endswith(VIDEO_FILE):
        return dict(upload=ref[6:])
    return None


def film_of(canvases, document, card):
    """The card of the join card's film when it is on the canvas and of the videos linked into it now (settings.joined), as
    the page's "Done" (app/src/join/model.ts); else None."""
    joined = (document['cards'][card].get('settings') or {}).get('joined')
    if not isinstance(joined, dict) or not joined.get('sources') or joined.get('card') not in document['cards']:
        return None
    refs = [ref_of(document['cards'].get(link['from']['card'])) for link in clips_of(document, card)]
    views = canvases.resolve({ref for ref in [*refs, joined.get('ref')] if ref}) or {}
    if (views.get(joined.get('ref')) or {}).get('state') == 'missing':       # deleted from the library
        return None
    sources = [source_of(ref, views.get(ref)) for ref in refs]
    same = None not in sources and joined['sources'] == json.dumps(sources, ensure_ascii=False, separators=(',', ':'))
    return joined['card'] if same else None


def last_film(document, card):
    """The card a join card's next film goes on as its next version: the one with its last film, as long as that card still
    holds it, is not locked, is not one of the videos to join, and no other join card (a copy of this one) made it; else None
    (app/src/join/model.ts lastFilm)."""
    def made(row):
        joined = (row.get('settings') or {}).get('joined') if row['type'] == 'join' else None
        return joined if isinstance(joined, dict) and isinstance(joined.get('card'), str) else {}
    cards, joined = document['cards'], made(document['cards'][card])
    film = cards.get(joined.get('card'))
    if (film is None or film['type'] != 'shot' or film.get('locked')
            or not any(version.get('ref') and version['ref'] == joined.get('ref') for version in film.get('versions') or ())
            or any(link['from']['card'] == film['id'] for link in clips_of(document, card))
            or any(key != card and made(row).get('card') == film['id'] for key, row in cards.items())):
        return None
    return film['id']


def film_key(key, card):
    return 'join.' + hashlib.sha256(('%s\n%s' % (key, card)).encode('utf-8')).hexdigest()[:40]


ENDED_KEPT = 200


class Joins:
    def __init__(self, ops, concat=None):
        self.ops, self.concat = ops, concat
        self.lock, self.running = threading.Lock(), {}      # (canvas, card) -> {turn, stop, state}
        self.ended = {}                                     # the same -> how its last one ended, {state, code?, made?}

    def start(self, canvas, card, key, *, by):
        """Join `card`'s videos once all are finished; one join a card at a time, a second request being the same one. The
        same `key` sent again after its film was made finds it: the film's change carries the key."""
        key = film_key(key, card)
        with self.lock:
            row = self.running.get((canvas, card))
            if row is not None:
                return dict(card=card, state=row['state'])
        if self.ops._keyed(canvas, key):
            return dict(card=card, state='done')
        document = self.ops.document(canvas)['document']
        if (document['cards'].get(card) or {}).get('locked'):
            return dict(card=card, state='refused', reason='locked')
        if len(clips_of(document, card)) < 2:
            return dict(card=card, state='refused', reason='fewer_than_two_videos')
        made = film_of(self.ops.canvases, document, card)
        if made is not None:        # the same videos in the same order: the film there is
            return dict(card=card, state='done', made=made)
        turn = canvas_store.TURN.get()
        with self.lock:
            row = self.running.get((canvas, card))
            if row is None:
                row = self.running[canvas, card] = dict(turn=turn, stop=threading.Event(), state='waiting', key=key)
                threading.Thread(target=self._work, args=(canvas, card, row, by), name='canvas-join', daemon=True).start()
            return dict(card=card, state=row['state'])

    def asked(self, canvas, cards, key):
        """Whether these joins were asked for with this key before: then the canvas moved on by their own films."""
        return all(self.ops._keyed(canvas, film_key(key, card)) for card in cards)

    def stop(self, *, session=None, turn=None):
        """Stop what one conversation, or one message of it, is joining. Nothing is left behind."""
        with self.lock:
            rows = [row for row in self.running.values() if row['turn'] and (row['turn'] == turn or row['turn'].rpartition('.')[0] == session)]
        for row in rows:
            row['stop'].set()
        return len(rows)

    def states(self, canvas):
        """[{card, state, code?, made?, seconds?}] of the canvas's join cards asked for since FreeVideo started: waiting, running, or how it ended."""
        with self.lock:
            rows = {card: dict(row) for (where, card), row in self.ended.items() if where == canvas}
            rows.update({card: dict(state=row['state']) for (where, card), row in self.running.items() if where == canvas})
        return [dict(row, card=card) for card, row in rows.items()]

    def stop_cards(self, canvas, cards):
        """Stop the joins waiting or being made for these cards, whoever asked; the cards stopped."""
        with self.lock:
            rows = [(card, row) for (where, card), row in self.running.items() if where == canvas and card in cards]
        for _, row in rows:
            row['stop'].set()
        return [card for card, _ in rows]

    def busy(self, session=None, canvas=None):
        """Whether a film is being joined for a message of `session` on `canvas`; without them, for any message at all."""
        with self.lock:
            if session is None:
                return any(row['turn'] for row in self.running.values())
            return any(where == canvas and row['turn'] and row['turn'].rpartition('.')[0] == session for (where, _), row in self.running.items())

    def _tell(self, canvas, card, state, **more):
        self.ops.canvases.publish(canvas, dict(type='join', card=card, state=state, **more))

    def _work(self, canvas, card, row, by):
        state, more = 'failed', {}
        # A thread starts without its caller's context: the card it adds belongs to the same message, taken back with it.
        canvas_store.TURN.set(row['turn'])
        try:
            self._tell(canvas, card, 'waiting')
            state, more = self._join(canvas, card, row, by)
        except CanvasError as error:
            more = dict(code=error.code)
        except InterruptedError:     # video_concat.ConcatCancelled: stopped while another join was being made
            state = 'stopped'
        except Exception as error:  # noqa: BLE001 - the card says how it ended
            log.exception('[FreeVideo] A join card could not be joined')
            from .known_reasons import file_answer
            more = file_answer(error)
        finally:
            with self.lock:
                self.running.pop((canvas, card), None)
                self.ended.pop((canvas, card), None)
                self.ended[canvas, card] = dict(more, state=state)
                while len(self.ended) > ENDED_KEPT:
                    self.ended.pop(next(iter(self.ended)))
            self._tell(canvas, card, state, **more)

    def _ready(self, canvas, card, stop):
        """The sources in their order once every video is finished: (sources, None), or (None, how it ended)."""
        while not stop.is_set():
            document = self.ops.document(canvas)['document']
            if card not in document['cards']:
                return None, ('stopped', {})
            clips = [link['from']['card'] for link in clips_of(document, card)]
            refs = [ref_of(document['cards'].get(clip)) for clip in clips]
            views = self.ops.canvases.resolve({ref for ref in refs if ref}) or {}
            if len(clips) < 2:
                return None, ('failed', dict(code='fewer_than_two_videos'))
            if not any((views.get(ref) or {}).get('state') in ACTIVE for ref in refs):
                sources = [source_of(ref, views.get(ref)) for ref in refs]
                blank = [clip for clip, source in zip(clips, sources) if source is None]
                return (None, ('failed', dict(code='video_missing', cards=blank))) if blank else (sources, None)
            stop.wait(EVERY)
        return None, ('stopped', {})

    def _join(self, canvas, card, row, by):
        from . import video_concat
        concat, stop = self.concat or video_concat.concat_videos, row['stop']
        while True:
            sources, ended = self._ready(canvas, card, stop)
            if ended:
                return ended
            # One join at a time on this computer, the page's included. The videos may have changed while waiting for it.
            with video_concat.my_turn(stop.is_set):
                if self._ready(canvas, card, stop)[0] != sources:
                    continue
                row['state'], told = 'running', [None]
                self._tell(canvas, card, 'running')

                def progress(written, expected):
                    fraction = round(min(1., written / expected), 2) if expected else None
                    if fraction != told[0]:
                        told[0] = fraction
                        self._tell(canvas, card, 'running', fraction=fraction)
                try:
                    made = concat(sources, cancelled=stop.is_set, progress=progress)
                except video_concat.ConcatCancelled:
                    return 'stopped', {}
                except video_concat.ConcatError as error:
                    clips = clips_of(self.ops.document(canvas)['document'], card)
                    return 'failed', dict(code=error.code, **(dict(cards=[clips[error.index]['from']['card']])
                                                              if error.index is not None and error.index < len(clips) else {}))
            state, more = self._placed(canvas, card, made['id'], sources, row['key'], by)
            seconds = (made.get('geometry') or {}).get('seconds')
            return state, dict(more, **({'seconds': round(seconds, 1)} if isinstance(seconds, (int, float)) else {}))

    def _placed(self, canvas, card, work, sources, key, by):
        """The joined video as a new version of the card that holds the last one, or, while there is none, on a new shot card
        beside the join card (run.ts placed)."""
        from .canvas_objects import next_version
        from .canvas_ops import card_size, free_place
        new = 'j' + work.rpartition('/')[2][:16]
        for _ in range(12):
            found = self.ops.document(canvas)
            document = found['document']
            if card not in document['cards']:
                return 'done', dict(work='work:' + work)        # the card is gone; the video is in the library
            made = last_film(document, card)
            if made is not None:        # one more version takes nothing from a person who has the card open
                film = document['cards'][made]
                version = next_version(film)
                put = dict(op='update', id=made, set=dict(versions=[*map(dict, film['versions']), dict(id=version, ref='work:' + work)], current=version))
            else:
                made = new
                shot = dict(id=made, type='shot', title='', current='v1', versions=[dict(id='v1', ref='work:' + work)], settings={})
                shot['rect'] = free_place(document, card_size(shot), card)
                put = dict(op='add', card=shot)
            joined = dict(card=made, ref='work:' + work, sources=json.dumps(sources, ensure_ascii=False, separators=(',', ':')))
            settings = dict(document['cards'][card].get('settings') or {}, joined=joined)
            try:
                self.ops.change(canvas, found['revision'], key, [put, dict(op='update', id=card, set=dict(settings=settings))], by=by)
                return 'done', dict(work='work:' + work, made=made)
            except CanvasError as error:
                if error.code == 'not_found' and by != 'server':    # deleted since it was asked for: there when it is restored
                    by = 'server'
                elif error.code != 'stale_revision':
                    raise
        return 'done', dict(work='work:' + work)
