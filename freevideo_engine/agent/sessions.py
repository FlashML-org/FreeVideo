"""Append-only work conversations, independent of HTTP and the model runtime."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import secrets
import threading
import time

from . import errors, schema
from .jobs import JobError
from .spec import SpecError
from .. import shared_file
from ..monitoring import save

MAX_EVENT_BYTES = 16 * 1024
STORY_BYTES, STORY_LINE = 12_000, 2000  # A film's outline in the chat: bytes of one message, characters of one line.
MAX_LINE_TEXT = 8000  # Characters of a message's text in a line of the conversation file.
MAX_LINE_TITLE = 120  # Characters of a conversation's name in a line of the file.


# Folders under input/freevideo/agent that a conversation names: uploads and media-tool results (a 32-hex folder under
# assets), a task's own folder (j...) and an image-editing session's (i-...).
FOLDER_NAMED = re.compile(r'freevideo/agent/(?:assets/[0-9a-f]{32}|j[0-9a-f]{6,}|i-[0-9a-f]{32})(?![0-9a-zA-Z_-])')


class SessionError(JobError):
    def view(self):
        if self.code == 'invalid_request':
            return errors.validation(self.details['details'])
        if self.code == 'not_found':
            return errors.build(self.code, kind='session')
        return super().view()


def _check(shape, value):
    try:
        return schema.validate(shape, value)
    except SpecError as error:
        raise SessionError('invalid_request', 'Invalid session fields', details=error.errors) from None


def _saved_shapes():
    """What a saved file is read with. A newer FreeVideo may save longer messages and names than this one writes;
    they are read in full, so a conversation does not disappear after going back a version."""
    meta, event = deepcopy(schema.session_metadata()), deepcopy(schema.session_event(stored=True, line=True))
    meta['properties']['title'] = schema.nullable(dict(type='string'))
    for variant in event['oneOf']:
        kind = variant['properties']['type']['const']
        name = dict(message='text', control='title').get(kind)
        if name:
            variant['properties'][name] = dict(type='string')
    return meta, event


def _invalid(field, allowed):
    return SessionError('invalid_request', 'Invalid session event',
                        details=[schema.diagnostic(field, allowed, None)])


def _stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def _line(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')


def _size(row):
    """Bytes of a line that count against its limit: its pictures are bounded by their number and the length of a name."""
    return len(_line({key: value for key, value in row.items() if key != 'attachments'}))


def _opening(row):
    """What a line holds of a message too long for it: as much of its start as fits, marked as cut."""
    kept = MAX_LINE_TEXT - 1
    while kept and _size(dict(row, text=row['text'][:kept] + '…')) > MAX_EVENT_BYTES:
        kept = kept * 7 // 8
    return row['text'][:kept] + '…'


HELD_SECONDS = 600          # how long the one that took a message counts as the one at work on it
ASIDE_SECONDS = 300
STAGE_SECONDS = 120
QUIET_SECONDS = 24 * 3600    # without a word from another device, and with devices shut out, files of this computer are not asked for
QUIET_KEPT = 600             # how much of it a restart may lose
# Changes an agent asks for together reach FreeVideo within this many seconds; reading an answer and asking again takes longer.
TOGETHER = 1.5

# Beside a conversation, of the answer to a confirmation: where it was given, and that a yes is used up or withdrawn.
ANSWER_NOTES = ('host', 'device', 'unknown', 'used', 'withdrawn')


def words_now(within=7200):
    """The person's newest message in any conversation of this engine, ('<conversation>.<seq>', when: a time.time()), if it is not
    older than `within` seconds: what an assistant does now, it does for that. And when the assistant last said something there, or
    None. (None, None, None) where nobody has spoken here, or not for long."""
    return Sessions.here.newest_words(within) if Sessions.here is not None else (None, None, None)


class Sessions:
    here = None     # the engine's own (routes.py)

    def __init__(self, root: Path, *, clock=time.time, max_events=20000, steady=time.monotonic):
        self.root = Path(root)
        self.clock, self.steady = clock, steady
        self.max_events = max_events
        self.lock = threading.Lock()
        self.on_stop = []  # HTTP invokes these after persisting a user stop.
        self._meta = {}
        self._unreadable = set()
        self._ids = {}
        self._clients = {}
        self._initial_seq = {}
        self._readers = {}
        self.device_may_speak = lambda: True    # routes.py: the person at this computer has allowed it, and it still holds
        self.device_may_have_spoken = lambda: True  # routes.py: other devices could open FreeVideo at some time, for words kept before their place was
        # One order over all conversations: when another device's words were last given to an assistant (after a restart a
        # file says that it happened), and when this computer's words, once given, had been written. By their writing: an
        # assistant can read an old conversation again whenever it likes. What the person here has let it use where.
        self._order, self._device_given, self._host_wrote, self._host_given, self._may_use = 1, 0, {}, {}, set()
        self._aside = {}  # (session, reader): when, and the user's messages given with an answer to something else, not yet with a wait.
        self._shares = {}       # conversation: {reader: the readers it shares the user's messages with, each given to one}
        self._left = {}         # conversation: the assistants it was handed on from: they hear nothing there until it is handed back
        self._before = {}       # conversation: those it was with, undecided yet: one of the two has not waited for words
        self._holds = {}        # conversation: (the reader whose wait took the user's last message there, when)
        self._taken = {}        # (conversation, reader): messages up to here went to one it shares them with
        self._stop_refused = {}                  # When an agent's changes were refused for it, and which.
        self._stops, self._stops_heard = {}, {}  # The user's last stop since FreeVideo started, and which agent was told of it.
        self._others_seq = {}  # Last event somebody else wrote: an answer, a step, a question.
        self._busy = {}  # sid: the reader that took words of the user's there and has not waited for more since
        self._has = {}  # (sid, reader): the user's newest words it has, by its inbox or by reading the conversation
        self._elsewhere_gone = ''  # When the newest words from elsewhere were said that an agent was given in a conversation deleted since.
        self._over = {}  # sid: how far the words there are over: the agent that was given them has waited for more since
        self._undone = {}  # (sid, reader): after which line there the words start that it has and has not waited for more since
        self._user_seq = {}  # Last event the user wrote; unread() skips the file when nothing is newer.
        self._said_at = {}  # when the user last wrote there
        self._told_at = {}  # and the assistant
        self._turn = {}  # [last message the user wrote, the one they gave up on]: a turn is given up until they speak again.
        self._stage = {}  # What the agent last said it was doing: (key, when). Not kept across restarts.
        # When each session began or its user last acted in it (spoke, answered), and the user's first words
        # there: the conversation the user is in, and what the page calls each one in its history.
        self._acted = {}
        self._said = {}
        self._device_named = set()      # conversations whose name another device gave
        self._titles = {}  # What the user named a conversation, over the first thing they said.
        self._chosen = set()
        self._waiters = {}
        self._partial = set()
        self._closing = set()  # Being deleted: no new work may start in them.
        self._contexts = {}  # sid -> ({seq: context}, {seq: whole text}, {seq: name}, {seq: where it was written}, {seq: withdrawn}, {confirmation: notes on its answer}, {seq of a name a device gave}, {seq: at, of what was sent on this computer}), read from the side file on first use.
        self.root.mkdir(parents=True, exist_ok=True)
        # Since a device was last heard: the seconds FreeVideo ran, by a clock nobody sets, and when they were counted last.
        self._device_quiet, self._counted = self._quiet_kept(), self.steady()
        if self._device_quiet is None:
            self._device_quiet = 0
        else:
            self._device_given = 1
        self._quiet_written = self._device_quiet
        self._load()
        self._elsewhere_gone = self._saved_gone()

    def _path(self, sid):
        _check(schema.obj(dict(id=schema.SESSION), ('id',)), dict(id=sid))
        return self.root / (sid + '.jsonl')

    def _device_mark(self):
        return self.root / 'context' / 'device-heard'

    # What a message from the canvas is about (canvas, selected cards, proposal), and the whole of a message or a name
    # too long for a line, are kept beside the conversation, in context/<sid>.jsonl, never in the conversation's own lines:
    # FreeVideo 0.6.18 checks every line against its event schema and drops a line with a field it does not know or a
    # text too long, and every line after it. Readers get them merged in; not that a message was sent on this computer
    # ({seq, at, here}), which is for said_here alone.
    # The time alone of _elsewhere_gone, so that a restart does not forget it.
    @property
    def _gone_path(self):
        return self.root / 'context' / 'elsewhere-deleted.json'

    def _saved_gone(self):
        try:
            at = json.loads(self._gone_path.read_text(encoding='utf-8'))['at']
            return at if isinstance(at, str) and datetime.fromisoformat(at.replace('Z', '+00:00')) else _stamp(self.clock())
        except FileNotFoundError:
            return ''
        except (OSError, ValueError, KeyError, TypeError):
            return _stamp(self.clock())     # not known: only what is said from now on

    def _context_path(self, sid):
        return self.root / 'context' / (sid + '.jsonl')

    def _beside(self, sid):
        found = self._contexts.get(sid)
        if found is None:
            found = {}, {}, {}, {}, {}, {}, set(), {}, {}
            place = dict(seq=schema.number(1, integer=True), mid=schema.CHAT_ID)
            try:
                with self._context_path(sid).open('rb') as stream:
                    for line in stream:
                        try:
                            row = json.loads(line)
                            if isinstance(row, dict) and 'named' in row:
                                _check(schema.obj(dict(seq=place['seq'], named={'const': 'device'}), ('seq', 'named')), row)
                                found[6].add(row['seq'])
                                continue
                            if isinstance(row, dict) and 'title' in row:
                                _check(schema.obj(dict(seq=place['seq'], title=dict(type='string')), ('seq', 'title')), row)
                                found[2][row['seq']] = row['title']
                                continue
                            if isinstance(row, dict) and 'from' in row:
                                _check(schema.obj(dict(place, **{'from': schema.ORIGIN}), ('seq', 'mid', 'from')), row)
                                found[3][row['seq']] = (row['mid'], row['from'])
                                continue
                            if isinstance(row, dict) and 'confirm' in row:
                                _check(schema.obj(dict(confirm=schema.CONFIRM_ID, answer=schema.enum(ANSWER_NOTES)), ('confirm', 'answer')), row)
                                found[5].setdefault(row['confirm'], set()).add(row['answer'])
                                continue
                            if isinstance(row, dict) and 'left' in row:
                                _check(schema.obj(dict(left=schema.array(schema.string(80))), ('left',)), row)
                                self._left[sid] = set(row['left'])
                                continue
                            if isinstance(row, dict) and 'withdrawn' in row:
                                _check(schema.obj(dict(place, withdrawn={'const': True}), ('seq', 'mid', 'withdrawn')), row)
                                found[4][row['seq']] = (row['mid'], True)
                                continue
                            if isinstance(row, dict) and 'guide' in row:
                                _check(schema.obj(dict(place, guide=schema.PLUGIN_GUIDE_KEPT), ('seq', 'mid', 'guide')), row)
                                found[8][row['seq']] = (row['mid'], row['guide'])
                                continue
                            if isinstance(row, dict) and 'here' in row:
                                _check(schema.obj(dict(seq=place['seq'], at=schema.string(40), here={'const': True}), ('seq', 'at', 'here')), row)
                                found[7][row['seq']] = row['at']
                                continue
                            kind = 'text' if isinstance(row, dict) and 'text' in row else 'context'
                            _check(schema.obj(dict(place, **{kind: dict(type='string') if kind == 'text'
                                                             else schema.CHAT_CONTEXT}), ('seq', 'mid', kind)), row)
                        except (ValueError, UnicodeDecodeError, SessionError):
                            continue
                        found[kind == 'text'][row['seq']] = (row['mid'], row[kind])
            except OSError:
                pass
            self._contexts[sid] = found
        return found

    def _keep_beside(self, sid, row, *, durable=False):
        side = self._context_path(sid)
        side.parent.mkdir(parents=True, exist_ok=True)
        with side.open('ab') as stream:
            # A line cut by a crash is skipped on reading; the newline first keeps the next one whole.
            stream.write(b'\n' + _line(row) + b'\n')
            if durable:
                stream.flush()
                os.fsync(stream.fileno())

    def _whole_title(self, sid, row):
        """The name a renamed event gives, whole: its line holds only the opening of a long one."""
        line = row['title']
        if len(line) == MAX_LINE_TITLE and line.endswith('…'):
            whole = self._beside(sid)[2].get(row.get('seq'))
            if whole is not None and whole.startswith(line[:-1]):
                return whole
        return line

    def _with_context(self, sid, rows):
        # Only onto the very message it was written for: same place and same message id. A conversation an older
        # FreeVideo continued, or whose number a new one took, does not borrow another message's context or words.
        contexts, texts, _, origins, withdrawn, _, _, _, guides = self._beside(sid)
        last = self._turn.get(sid, (0,))[0]

        def merged(row):
            if row.get('type') == 'control' and 'title' in row:
                return dict(row, title=self._whole_title(sid, row))
            if row.get('type') != 'message':
                return row
            mid, whole = texts.get(row.get('seq'), (None, None))
            if whole is not None and mid == row.get('mid') and whole.startswith(row['text'][:-1]):
                row = dict(row, text=whole)
            mid, context = contexts.get(row.get('seq'), (None, None))
            if context is not None and mid == row.get('mid'):
                row = dict(row, context=deepcopy(context))
            mid, origin = origins.get(row.get('seq'), (None, None))
            if origin is not None and mid == row.get('mid'):
                row = dict(row, **{'from': origin})
            mid, guide = guides.get(row.get('seq'), (None, None))
            if guide is not None and mid == row.get('mid'):
                from ..plugin_guides import told
                row = dict(row, plugin_guide=told(guide, row['seq'] == last))
            if row.get('mid') is not None and withdrawn.get(row.get('seq'), (None,))[0] == row['mid']:
                row = dict(row, withdrawn=True)
            return row
        return [merged(row) for row in rows]

    def _forget_orphan_contexts(self):
        # An older FreeVideo deletes only the files it knows: what a deleted conversation was about goes now.
        try:
            sides = list((self.root / 'context').glob('s*.jsonl'))
        except OSError:
            return
        for side in sides:
            if side.stem not in self._meta and not (self.root / (side.stem + '.jsonl')).exists():
                try:
                    side.unlink()
                except OSError:
                    pass

    def _get(self, sid):
        self._path(sid)
        if sid not in self._meta:
            raise SessionError('not_found', 'Session does not exist')
        return self._meta[sid]

    def _load(self):
        try:
            paths = sorted(self.root.glob('s*.jsonl'))
        except OSError:
            logging.getLogger(__name__).warning('Could not list saved sessions; starting without them')
            return
        for path in paths:
            sid = path.stem
            if schema.issues(schema.SESSION, sid):
                continue
            try:
                if path.is_symlink():
                    continue
                self._load_file(path, sid)
            except (OSError, ValueError, UnicodeDecodeError, SessionError, AttributeError) as error:
                # One unreadable file must not stop the agent from starting.
                for table in (self._meta, self._ids, self._clients, self._acted, self._said, self._initial_seq, self._user_seq, self._others_seq):
                    table.pop(sid, None)
                self._chosen.discard(sid)
                self._partial.discard(sid)
                if not isinstance(error, FileNotFoundError):
                    self._unreadable.add(sid)
                    logging.getLogger(__name__).warning('Skipped an unreadable session file')
        self._forget_orphan_contexts()

    def _load_file(self, path, sid):
        with path.open('rb') as stream:
            first = stream.readline()
            if not first.endswith(b'\n'):
                return  # Creation has not committed a complete header yet.
            meta = json.loads(first)
            if meta.get('session') != sid:
                raise _invalid('/session', 'the session id of the saved file')
            saved_meta, saved_event = _saved_shapes()
            _check(saved_meta, meta)
            self._meta[sid] = dict(id=sid, title=meta['title'], created_at=meta['created_at'],
                updated_at=meta['created_at'], client=meta['client'], last_seq=0, stopped=False)
            self._ids[sid] = {}
            self._clients[sid] = {meta['client']} if meta['client'] else set()
            self._acted[sid] = (meta['created_at'], 1)
            if meta.get('by') == 'user':
                self._chosen.add(sid)
            for row in stream:
                if not row.endswith(b'\n'):
                    self._partial.add(sid)
                    break
                try:
                    event = json.loads(row)
                    _check(saved_event, event)
                    # A row that cannot be read is skipped alone; only a number already read is not read again.
                    if event['seq'] <= self._meta[sid]['last_seq']:
                        continue
                except (ValueError, UnicodeDecodeError, SessionError):
                    # Also skips an interrupted tail separated by a later append.
                    continue
                self._fold(sid, event)
            self._initial_seq[sid] = self._meta[sid]['last_seq']
        self._unreadable.discard(sid)

    @property
    def unreadable(self):
        with self.lock:
            return len(self._unreadable)

    def _fold(self, sid, event):
        meta = self._meta[sid]
        if event['type'] == 'control' and event['action'] == 'renamed' and event['by'] == 'user':
            # Naming a conversation is not activity in it: it keeps its place in the list and gives the agent nothing to read.
            meta['last_seq'] = event['seq']
            title = self._whole_title(sid, event)
            (self._device_named.add if event['seq'] in self._beside(sid)[6] else self._device_named.discard)(sid)
            if title.strip():
                meta['title'] = title
                self._titles[sid] = title.strip()
            else:
                self._titles.pop(sid, None)
            return
        meta.update(last_seq=event['seq'], updated_at=event['at'])
        turn = self._turn.setdefault(sid, [0, 0])
        if event['by'] != 'user':
            self._others_seq[sid] = event['seq']
        if event['by'] == 'agent' and event['type'] == 'message':
            self._told_at[sid] = event['at']
        if event['by'] == 'user' and event['type'] == 'message':
            turn[0] = event['seq']
            self._said_at[sid] = event['at']
        elif event['type'] == 'control' and event['action'] == 'abandoned':
            turn[1] = turn[0]
        if event['type'] == 'control' and event['action'] in ('stopped', 'abandoned'):
            self._drop_aside(sid)       # what was stopped is not asked for once more
        if event['by'] == 'user':
            self._user_seq[sid] = event['seq']
            # No counter here: the order must come out the same when the files are read again after a
            # restart, so two things in one clock tick are ordered by what they are, then by session.
            self._acted[sid] = max(self._acted[sid], (event['at'], 0))
            self._chosen.add(sid)
            if event['type'] == 'message' and sid not in self._said:
                self._said[sid] = event['text'].strip()[:60]
        if event.get('client'):
            self._clients[sid].add(event['client'])
        if event.get('id'):
            self._ids[sid][event['id']] = event
        if event['type'] == 'control':
            if event['action'] in ('stopped', 'resumed'):
                meta['stopped'] = event['action'] == 'stopped'
            elif event['action'] == 'renamed':
                meta['title'] = event['title']

    def _write(self, sid, value, *, create=False):
        flags = os.O_WRONLY | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0)
        if create:
            flags |= os.O_CREAT | os.O_EXCL
        descriptor = os.open(self._path(sid), flags, 0o600)
        with os.fdopen(descriptor, 'wb') as stream:
            # Never truncate crash evidence. A separator lets new whole lines survive.
            stream.write((b'\n' if sid in self._partial else b'') + _line(value) + b'\n')
            stream.flush()
            os.fsync(stream.fileno())
        self._partial.discard(sid)

    def create(self, *, title=None, client=None, by='agent') -> dict:
        meta = dict(session='s' + secrets.token_hex(6), title=title, created_at=_stamp(self.clock()),
                    client=client, by=by)
        _check(schema.session_metadata(), meta)
        with self.lock:
            while True:
                sid = meta['session']
                try:
                    self._write(sid, meta, create=True)
                    break
                except FileExistsError:
                    meta['session'] = 's' + secrets.token_hex(6)
            self._meta[sid] = dict(id=sid, title=title, created_at=meta['created_at'],
                updated_at=meta['created_at'], client=client, last_seq=0, stopped=False)
            self._ids[sid], self._clients[sid] = {}, {client} if client else set()
            self._initial_seq[sid] = 0
            self._acted[sid] = (meta['created_at'], 1)
            self._unreadable.discard(sid)
            if by == 'user':
                self._chosen.add(sid)
            return deepcopy(self._meta[sid])

    def require_open(self, sid) -> None:
        """not_found unless the conversation exists and is not being deleted; work calls this as it is committed."""
        with self.lock:
            self._get(sid)
            if sid in self._closing:
                raise SessionError('not_found', 'Session does not exist')

    def begin_delete(self, sid) -> None:
        """Refuse new work in the conversation until delete() or end_delete(); the caller then checks for work in it."""
        with self.lock:
            self._get(sid)
            self._closing.add(sid)

    def end_delete(self, sid) -> None:
        with self.lock:
            self._closing.discard(sid)

    def delete(self, sid) -> list:
        """Forget a conversation and remove its file. A wait in it ends empty; anything later says not_found.

        Returns the chat pictures it named, for the caller to remove when nothing else names them."""
        with self.lock:
            self._get(sid)
            try:
                # What an agent was told from elsewhere it still knows when the conversation is gone (said_here).
                given = self._given(sid)
                self._elsewhere_gone = max([self._elsewhere_gone, *(at for seq, at, here in self._user_words(sid, 0) if not here and seq <= given)])
            except OSError:
                self._elsewhere_gone = _stamp(self.clock())
            if self._elsewhere_gone:
                try:
                    self._gone_path.parent.mkdir(parents=True, exist_ok=True)
                    save(self._gone_path, dict(at=self._elsewhere_gone))
                except OSError:
                    logging.getLogger(__name__).warning('Could not note when the last words from elsewhere were said')
            try:
                named = sorted(set(re.findall(r'(?<![0-9a-f])[0-9a-f]{64}\.(?:png|jpg|jpeg|webp)',
                                              self._path(sid).read_text(encoding='utf-8', errors='replace'))))
            except OSError:
                named = []
            try:
                text = self._path(sid).read_text(encoding='utf-8', errors='replace')
            except OSError:
                text = ''
            self.folders_of_deleted = sorted(set(FOLDER_NAMED.findall(text)))
            self._path(sid).unlink(missing_ok=True)
            self._context_path(sid).unlink(missing_ok=True)
            self._contexts.pop(sid, None)
            self._closing.discard(sid)
            waiters = self._waiters.pop(sid, ())
            for kept in (self._meta, self._ids, self._clients, self._initial_seq, self._user_seq, self._others_seq, self._turn, self._said_at, self._told_at, self._stage, self._acted, self._said, self._titles, self._stops, self._over):
                kept.pop(sid, None)
            self._chosen.discard(sid)
            self._device_named.discard(sid)
            self._partial.discard(sid)
            for key in [key for key in self._readers if key[0] == sid]:
                del self._readers[key]
            self._drop_aside(sid)
            self._shares.pop(sid, None)
            self._left.pop(sid, None)
            self._before.pop(sid, None)
            self._holds.pop(sid, None)
            self._host_given.pop(sid, None)
            self._host_wrote = {key: order for key, order in self._host_wrote.items() if key[0] != sid}
            self._may_use = {key for key in self._may_use if key[0] != sid}
            for key in [key for key in self._taken if key[0] == sid]:
                del self._taken[key]
            self._busy.pop(sid, None)
            for kept in (self._has, self._undone):
                for key in [key for key in kept if key[0] == sid]:
                    del kept[key]
        for loop, signal in waiters:
            try:
                loop.call_soon_threadsafe(signal.set)
            except RuntimeError:
                pass  # A closed client loop no longer needs notification.
        return named

    def other_text(self, sid):
        """The text of every other conversation, to tell whether a folder is still named. One that cannot be read raises:
        it may name it."""
        with self.lock:
            parent, pieces = self._path(sid).parent, []
            for path in parent.glob('*.jsonl'):
                if path != self._path(sid):
                    try:
                        pieces.append(path.read_text(encoding='utf-8', errors='replace'))
                    except FileNotFoundError:
                        pass
        return ''.join(pieces)

    def list(self, *, limit=50, before=None) -> dict:
        _check(schema.session_schema('list'), dict(limit=limit, **({'before': before} if before is not None else {})))
        with self.lock:
            rows = sorted(self._meta.values(), key=lambda r: (r['updated_at'], r['id']), reverse=True)
            if before is not None:
                self._get(before)
                start = next(i for i, row in enumerate(rows) if row['id'] == before) + 1
                rows = rows[start:]
            page = rows[:limit]
            return dict(sessions=deepcopy(page), next_before=page[-1]['id'] if len(rows) > limit else None)

    def get(self, sid) -> dict:
        with self.lock:
            return deepcopy(self._get(sid))

    def taken_until(self, sid) -> int:
        """The last event any assistant has been given of this conversation; what was there before FreeVideo started counts."""
        with self.lock:
            self._get(sid)
            return max([seq for (own, _), seq in self._readers.items() if own == sid], default=self._initial_seq[sid])

    def device_spoke(self, sid) -> bool:
        """Whether another device may have said something in this conversation: words not known to be written on this
        computer (those kept before it was noted) count as a device's, where one could open FreeVideo at all."""
        with self.lock:
            self._get(sid)
            return self._device_spoke(sid)

    def _device_spoke(self, sid):
        places = {row.get('from') for row in self._with_context(sid, self._events(sid, 0, self.max_events))
                  if row['by'] == 'user' and row['type'] == 'message'}
        return 'device' in places or None in places and self.device_may_have_spoken()

    def heard(self, sid, rows) -> None:
        """These rows go to an assistant now, by whatever way."""
        with self.lock:
            self._heard(sid, rows)

    def _heard(self, sid, rows):
        places = {row.get('from') for row in rows if row.get('by') == 'user' and row.get('type') == 'message'}
        self._host_given[sid] = max([self._host_given.get(sid, 0), *(self._host_wrote.get((sid, row['seq']), 0) for row in rows)])
        names = self._beside(sid)[6]
        if 'device' in places or names and any(row.get('type') == 'control' and 'title' in row and row['seq'] in names for row in rows):
            self._device_heard()

    def names_heard(self, sids) -> None:
        """An assistant is given these conversations' names."""
        with self.lock:
            if self._device_named.intersection(sids):
                self._device_heard()

    def device_heard(self) -> None:
        """An assistant is given what another device wrote, by another way than a conversation (a cast card)."""
        with self.lock:
            self._device_heard()

    def _device_heard(self):
        self._order += 1
        self._device_given = self._order
        self._device_quiet, self._quiet_written, self._counted = 0, 0, self.steady()
        mark = self._device_mark()
        try:
            mark.parent.mkdir(parents=True, exist_ok=True)
            with mark.open('w'):        # emptied, which needs no room on the disk: from nothing again
                pass
        except OSError as error:
            logging.getLogger(__name__).warning('That a device was heard was not kept (%s)', type(error).__name__)

    def _quiet_kept(self):
        """The seconds kept in the mark; 0 when it cannot be read or understood, None when no device was ever heard."""
        try:
            with self._device_mark().open('rb') as stream:
                text = stream.read(16)
        except FileNotFoundError:
            return None
        except OSError:
            return 0
        return int(text) if re.fullmatch(rb'[0-9]{1,15}', text) else 0

    def _count_quiet(self):
        now = self.steady()
        self._device_quiet, self._counted = self._device_quiet + max(0, now - self._counted), now

    def keep_quiet(self) -> None:
        """Called over and over while FreeVideo runs: keeps, now and then, how long no device was heard. What is lost with a
        stop, and the time FreeVideo does not run, is not counted: asked for longer, never for less."""
        with self.lock:
            if not self._device_given:
                return
            self._count_quiet()
            since = self._device_quiet - self._quiet_written
            if since < QUIET_KEPT:
                return
            # What is there now may be less than was written: another process heard one.
            self._device_quiet = min(self._device_quiet, (self._quiet_kept() or 0) + since)
            self._quiet_written = int(self._device_quiet)
            try:
                self._device_mark().write_bytes(b'%d' % self._quiet_written)
            except OSError as error:
                logging.getLogger(__name__).warning('How long no device was heard was not kept (%s)', type(error).__name__)

    def _long_quiet(self):
        """Devices may not speak now, and none was heard for a day of FreeVideo running."""
        self._count_quiet()
        return self._device_quiet >= QUIET_SECONDS and not self.device_may_speak()

    def may_use(self, sid, digest) -> bool:
        """Whether an assistant may bring this content (its SHA-256) of this computer into FreeVideo without the person
        here being asked. Not by the conversation alone, which the assistant names itself: once it has heard another
        device, whatever it brings may be the device's wish, until this computer has written to it since, and then there only;
        or until devices are shut out and long quiet (_long_quiet). Where a device has spoken it is asked for good."""
        with self.lock:
            if sid is None or sid not in self._meta:
                return not self._device_given
            if (sid, digest) in self._may_use:
                return True
            return not self._device_spoke(sid) and (not self._device_given or self._host_given.get(sid, 0) > self._device_given or self._long_quiet())

    def follows_device(self, sid) -> bool:
        """Whether what an assistant writes in this conversation now may be another device's words, to be remembered as such
        (canvas_origin.FOLLOWS): as in may_use, but words of an unknown place count only until this computer wrote there."""
        with self.lock:
            if not self._device_given and not self.device_may_have_spoken():
                return False
            if sid is None or sid not in self._meta:
                return bool(self._device_given)
            places = [row.get('from') for row in self._with_context(sid, self._events(sid, 0, self.max_events))
                      if row['by'] == 'user' and row['type'] == 'message']
            if 'device' in places or places and places[-1] is None:
                return True
            return bool(self._device_given) and self._host_given.get(sid, 0) <= self._device_given and not self._long_quiet()

    def for_device(self, sid) -> bool:
        """Whether what an assistant starts in this conversation now is another device's wish: the user spoke there last from
        one, known for certain. Such work ends with the permission, so unlike may_use a doubt is nobody's loss but the
        person's here: words of an unknown place, and conversations the assistant opened itself, are not a device's."""
        with self.lock:
            if sid is None or sid not in self._meta:
                return False
            said = [row for row in self.for_assistant(self._with_context(sid, self._events(sid, 0, self.max_events)))
                    if row['by'] == 'user' and row['type'] == 'message']
            return bool(said) and said[-1].get('from') == 'device'

    def let_use(self, sid, digest) -> None:
        """The person at this computer said yes to this content, for this conversation."""
        with self.lock:
            self._get(sid)
            self._may_use.add((sid, digest))

    def _note_answer(self, sid, id, note):
        if note not in self._beside(sid)[5].setdefault(id, set()):
            self._keep_beside(sid, dict(confirm=id, answer=note), durable=True)
            self._beside(sid)[5][id].add(note)

    def _approval_stands(self, sid, id):
        notes = self._beside(sid)[5].get(id, set())
        if notes & {'used', 'withdrawn'}:
            return False
        return 'host' in notes or 'device' not in notes and not self.device_may_have_spoken() or self.device_may_speak()

    def use_approval(self, sid, id) -> bool:
        """The one use of the user's yes to a confirmation; False when it was used, or was another device's (an unknown place
        counts as one) and devices may not speak any more: then the person at this computer is asked."""
        with self.lock:
            self._get(sid)
            stands = self._approval_stands(sid, id)
            self._beside(sid)[5].setdefault(id, set())
            try:
                self._note_answer(sid, id, 'used' if stands else 'withdrawn')
            except OSError as error:
                logging.getLogger(__name__).warning('The use of an answer was not marked on disk (%s)', type(error).__name__)
                self._beside(sid)[5][id].add('used')
            return stands

    def settle(self, sid) -> None:
        """Another device's words that no assistant has taken, when devices may not speak any more (device_may_speak):
        withdrawn, for good. Asked before every handing over, so it holds however the permission ended."""
        with self.lock:
            self._settle(sid)

    def _settle(self, sid):
        if sid not in self._meta:
            return
        for id, notes in list(self._beside(sid)[5].items()):
            row = self._ids[sid].get(id)
            if notes == {'device'} and row and row['state'] == 'approved' and not self._approval_stands(sid, id):
                try:
                    self._note_answer(sid, id, 'withdrawn')
                except OSError as error:
                    notes.add('withdrawn')
                    logging.getLogger(__name__).warning('A withdrawn answer was not marked on disk (%s)', type(error).__name__)
        taken = max([seq for (own, _), seq in self._readers.items() if own == sid], default=self._initial_seq[sid])
        # Asked with every look into the inbox: the conversation is read only when a device's words may still wait there.
        _, _, _, origins, withdrawn, *_ = self._beside(sid)
        if not any(seq > taken and place == 'device' and withdrawn.get(seq, (None,))[0] != mid for seq, (mid, place) in origins.items()):
            return
        waiting = [row for row in self._with_context(sid, self._events(sid, taken, self.max_events))
                   if row.get('from') == 'device' and not row.get('withdrawn')]
        if waiting and not self.device_may_speak():
            for row in waiting:
                self._beside(sid)[4][row['seq']] = (row['mid'], True)      # first here: a full disk withdraws them too
                try:
                    self._keep_beside(sid, dict(seq=row['seq'], mid=row['mid'], withdrawn=True), durable=True)
                except OSError as error:
                    logging.getLogger(__name__).warning('Withdrawn words were not marked on disk (%s)', type(error).__name__)

    def settle_all(self) -> None:
        with self.lock:
            sids = list(self._meta)
        for sid in sids:
            self.settle(sid)

    def withdrawn(self, sid) -> list[int]:
        with self.lock:
            if sid not in self._meta:
                return []
            _, _, _, origins, withdrawn, *_ = self._beside(sid)
            return sorted(seq for seq, (mid, _) in withdrawn.items() if origins.get(seq, (None,))[0] == mid)

    @staticmethod
    def for_assistant(rows) -> list[dict]:
        """What an assistant is given of these rows: not the words that were withdrawn."""
        return [row for row in rows if not row.get('withdrawn')]

    def guide_of(self, sid, seq) -> dict | None:
        """What a plugin brought that the person picked for this message, whole: for the page."""
        with self.lock:
            return deepcopy(self._beside(sid)[8].get(seq, (None, None))[1])

    def append(self, sid, event: dict, *, by, client=None, context=None, origin=None, here=False, guide=None) -> dict:
        """origin: 'host' or 'device', where a message the user sends was written; told by the service that took the
        request, never by the event itself, and kept beside the conversation (_beside), as its context is.
        `guide`: words of a plugin the user picked for this message (plugin_guides.chosen), read by the service.
        `here`: the server saw the user send this message on this computer (said_here); no reader is told."""
        _check(schema.obj(dict(by=schema.enum(('user', 'agent', 'builtin', 'system'))), ('by',)), dict(by=by))
        _check(schema.obj(dict(client=schema.nullable(schema.string(80)))), dict(client=client))
        if not isinstance(event, dict):
            raise _invalid('/', 'an event object')
        event = deepcopy(event)
        with self.lock:
            meta = self._get(sid)
            kind = event.get('type')
            if kind == 'step' and event.get('state') == 'started' and 'id' not in event:
                event['id'] = 'st' + secrets.token_hex(5)
            previous = self._ids[sid].get(event.get('id')) if isinstance(event.get('id'), str) else None
            if kind in ('step', 'confirm'):
                initial = 'started' if kind == 'step' else 'asked'
                if event.get('state') != initial:
                    if previous is None or previous['type'] != kind or previous['state'] != initial:
                        raise _invalid('/id', 'the ID of an unfinished ' + kind)
                    inherited = {k: v for k, v in previous.items() if k not in ('seq', 'at', 'by', 'client')}
                    if kind == 'confirm' and any(k not in ('type', 'id', 'state') for k in event):
                        raise _invalid('/', 'a confirmation answer containing type, id and state only')
                    event = inherited | event
                elif previous is not None:
                    raise _invalid('/id', 'a new event ID')
            # The user's own words from the page may be of any length (their message id places the whole text), and so may
            # the name they give a conversation.
            long = by == 'user' and kind == 'message' and isinstance(event.get('mid'), str)
            named = by == 'user' and kind == 'control' and event.get('action') == 'renamed'
            _check(schema.session_event(), event)
            if kind == 'step' and by == 'user':
                raise SessionError('forbidden', 'Steps are written by the server')
            if kind == 'confirm' and ((event['state'] == 'asked') == (by == 'user')):
                raise SessionError('forbidden', 'Only the user may answer a confirmation')
            if kind == 'control' and event['action'] != 'renamed' and by != 'user':
                raise SessionError('forbidden', 'Only the user may stop or continue')
            if kind == 'message' and 'revises' in event and by != 'user':
                raise SessionError('forbidden', 'Only the user may rewrite a message')
            result = dict(event, seq=meta['last_seq'] + 1, at=_stamp(self.clock()), by=by)
            if client is not None:
                result['client'] = client
            whole = name = None
            if named and len(result['title']) > MAX_LINE_TITLE:
                name = result['title']
                result['title'] = name[:MAX_LINE_TITLE - 1] + '…'
            try:
                size = _size(result)
                if long and (size > MAX_EVENT_BYTES or len(result['text']) > MAX_LINE_TEXT):
                    whole = result['text']
                    result['text'] = _opening(result)
                    size = _size(result)
            except (ValueError, TypeError, UnicodeEncodeError):
                raise _invalid('/', 'finite UTF-8 JSON') from None
            if size > MAX_EVENT_BYTES:
                raise SessionError('too_large', 'Session event exceeds the byte limit', limit_bytes=MAX_EVENT_BYTES)
            if meta['last_seq'] >= self.max_events:
                raise SessionError('session_full', 'Session event limit reached')
            if context is not None:
                if kind != 'message' or by != 'user' or not isinstance(event.get('mid'), str):
                    raise _invalid('/context', 'only on a message the user sends from the page (with its message id)')
                _check(schema.CHAT_CONTEXT, context)
            if guide is not None:
                if kind != 'message' or by != 'user' or not isinstance(event.get('mid'), str):
                    raise _invalid('/guide', 'only on a message the user sends from the page (with its message id)')
                _check(schema.PLUGIN_GUIDE_KEPT, guide)
            answered = kind == 'confirm' and by == 'user' and event['state'] != 'asked'
            if origin is not None and (answered or named):
                _check(schema.ORIGIN, origin)
            elif origin is not None:
                if kind != 'message' or by != 'user' or not isinstance(event.get('mid'), str):
                    raise _invalid('/from', 'only on a message the user sends from the page (with its message id)')
                _check(schema.ORIGIN, origin)
            if whole is not None:
                # Before the line: a line must never be saved without the words it stands for.
                self._keep_beside(sid, dict(seq=result['seq'], mid=result['mid'], text=whole), durable=True)
            if name is not None:
                self._keep_beside(sid, dict(seq=result['seq'], title=name), durable=True)
            if named and origin == 'device':
                self._keep_beside(sid, dict(seq=result['seq'], named='device'), durable=True)
                self._beside(sid)[6].add(result['seq'])
            if answered:
                self._note_answer(sid, event['id'], origin or 'unknown')    # before the line: a yes is never kept without its place
            self._write(sid, result)
            if origin == 'host' and kind == 'message':
                self._order += 1
                self._host_wrote[sid, result['seq']] = self._order
            if name is not None:
                self._beside(sid)[2][result['seq']] = name
                result['title'] = name
            if whole is not None:
                self._beside(sid)[1][result['seq']] = (result['mid'], whole)
                result['text'] = whole
            if context is not None:
                self._keep_beside(sid, dict(seq=result['seq'], mid=result.get('mid'), context=context))
                self._beside(sid)[0][result['seq']] = (result.get('mid'), deepcopy(context))
                result = dict(result, context=deepcopy(context))
            if guide is not None:
                self._keep_beside(sid, dict(seq=result['seq'], mid=result['mid'], guide=guide))
                self._beside(sid)[8][result['seq']] = (result['mid'], deepcopy(guide))
            if origin is not None and kind == 'message':
                # Lost to a crash, the words are of an unknown place, and are taken for a device's (device_spoke).
                self._keep_beside(sid, {'seq': result['seq'], 'mid': result['mid'], 'from': origin})
                self._beside(sid)[3][result['seq']] = (result['mid'], origin)
                result = dict(result, **{'from': origin})
            if here is True and kind == 'message' and by == 'user':
                # After the line, and by its time too: another message that gets this number does not borrow it.
                try:
                    self._keep_beside(sid, dict(seq=result['seq'], at=result['at'], here=True))
                    self._beside(sid)[7][result['seq']] = result['at']
                except OSError:
                    logging.getLogger(__name__).warning('Where a message was sent from could not be saved; it counts as sent from elsewhere')
            self._fold(sid, result)
            if kind == 'control' and event['action'] == 'stopped':
                self._stops[sid] = result['seq']
            elif kind == 'control' and event['action'] == 'resumed':
                self._stop_refused = {key: value for key, value in self._stop_refused.items() if key[0] != sid}
            if kind in ('message', 'plan', 'step'):
                self._stage.pop(sid, None)
            for loop, signal in self._waiters.get(sid, ()):
                try:
                    loop.call_soon_threadsafe(signal.set)
                except RuntimeError:
                    pass  # A closed client loop no longer needs notification.
            return deepcopy(result)

    def finished_step(self, sid, event: dict, *, by) -> dict:
        """Write work that is already over as one step: it opens and finishes, like every other step."""
        if not isinstance(event, dict) or event.get('type') != 'step':
            raise _invalid('/', 'a step event')
        started = self.append(sid, {k: v for k, v in event.items() if k not in ('id', 'state')} | dict(state='started'),
                              by=by)
        return self.append(sid, dict(type='step', id=started['id'], state=event.get('state', 'done')), by=by)

    def _events(self, sid, after, limit):
        rows = []
        last = 0
        _, saved_event = _saved_shapes()
        with self._path(sid).open('rb') as stream:
            stream.readline()
            for line in stream:
                if not line.endswith(b'\n'):
                    break
                try:
                    row = json.loads(line)
                    _check(saved_event, row)
                    if row['seq'] <= last:
                        continue
                except (ValueError, UnicodeDecodeError, SessionError):
                    continue
                last = row['seq']
                if row['seq'] > after:
                    rows.append(row)
                    if len(rows) >= limit:
                        break
        return rows

    def events(self, sid, *, after=0, limit=500) -> list[dict]:
        _check(schema.session_schema('events'), dict(after=after, limit=limit))
        with self.lock:
            self._get(sid)
            return self._with_context(sid, self._events(sid, after, limit))

    def files(self, sid) -> dict[str, dict]:
        """The files on the user's messages in this conversation, the newest message's first and each once, with its row of
        file_names (what the user calls it, which saved video it is) when there is one. A message
        they rewrote no longer counts: the new one says which files it keeps."""
        with self.lock:
            if sid not in self._meta or not any(context.get('files') for _, context in self._beside(sid)[0].values()):
                return {}
            rows = self.for_assistant(self._with_context(sid, self._events(sid, 0, self.max_events)))
        rewritten = {row['revises'] for row in rows if 'revises' in row}
        found = {}
        for context in (row.get('context') or {} for row in reversed(rows) if row['seq'] not in rewritten):
            names = {row['ref']: row for row in context.get('file_names') or ()}
            for ref in context.get('files') or ():
                found[ref] = {**names.get(ref, {}), **found.get(ref, {})}
        return found

    async def wait(self, sid, *, after, seconds, types=None, by=None, leave=None) -> list[dict]:
        """Events after a cursor, waiting up to some seconds. leave, when given, ends an empty wait early
        once it answers true: wake() asks for that look when the user moves to another conversation."""
        _check(schema.session_schema('events'), dict(after=after, wait=seconds))
        if types is not None:
            _check(schema.array(schema.enum(('message', 'plan', 'step', 'confirm', 'control')), high=5), types)
        if by is not None:
            _check(schema.enum(('user', 'agent', 'builtin', 'system')), by)
        loop = asyncio.get_running_loop()
        signal = asyncio.Event()
        waiter = (loop, signal)
        deadline = loop.time() + seconds
        cursor = after
        def register():
            with self.lock:
                self._get(sid)
                self._waiters.setdefault(sid, set()).add(waiter)

        def read():
            with self.lock:
                if sid not in self._meta:
                    return [], None  # Deleted while waiting.
                rows = self._with_context(sid, self._events(sid, cursor, self.max_events))
                found = [row for row in rows if (types is None or row['type'] in types)
                         and (by is None or row['by'] == by)]
                return found[:500], rows[-1]['seq'] if rows else cursor

        def remove():
            with self.lock:
                waiters = self._waiters.get(sid)
                if waiters is not None:
                    waiters.discard(waiter)
                    if not waiters:
                        self._waiters.pop(sid)

        async def offload(work):
            # A cancelled to_thread keeps running. Finish registration/scanning before
            # removing its waiter, so a disconnect cannot leave a late registration.
            task = asyncio.create_task(asyncio.to_thread(work))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                await asyncio.gather(task, return_exceptions=True)
                raise

        try:
            await offload(register)
            while True:
                # Event operations stay on their loop. Clear before scanning: writes
                # after the scan schedule set() on the loop and cannot lose a wakeup.
                signal.clear()
                found, cursor = await offload(read)
                if found or cursor is None:
                    return found
                if leave is not None and await offload(leave):
                    return []
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return []
                try:
                    await asyncio.wait_for(signal.wait(), remaining)
                except asyncio.TimeoutError:
                    return []
        finally:
            await offload(remove)

    def answer_of(self, sid, event_id) -> dict | None:
        """The user's answer already written to one confirmation (its id), or None while it is still asked or unknown: a
        page that lost the reply to its answer sends it again, and the same answer is then taken as given."""
        with self.lock:
            self._get(sid)
            row = self._ids[sid].get(event_id) if isinstance(event_id, str) else None
            return deepcopy(row) if row and row['type'] == 'confirm' and row['state'] != 'asked' else None

    def confirmation(self, sid, digest) -> dict | None:
        """The newest server confirmation in this session for one operation digest, with its latest answer."""
        with self.lock:
            self._get(sid)
            rows = [e for e in self._ids[sid].values() if e['type'] == 'confirm' and e.get('digest') == digest]
            return deepcopy(max(rows, key=lambda e: e['seq'])) if rows else None

    def latest_for(self, client) -> str | None:
        with self.lock:
            rows = [row for sid, row in self._meta.items() if client in self._clients[sid]]
            return max(rows, key=lambda r: (r['updated_at'], r['id']))['id'] if rows else None

    def _gone(self, sid, client) -> bool:
        """Whether this conversation went on with another assistant (hand_over). Only one with several names in it can have."""
        if len(self._clients[sid]) < 2:
            return False
        self._beside(sid)
        return client in self._left.get(sid, ())

    def hand_over(self, sid, client, *, listens=True) -> None:
        """The user speaks to `client` in a conversation that is with another assistant: it goes on there, from where that
        one had read to. Once it `listens` (it waits for the user's words), the other one hears nothing there any more; back
        again, it hears them in its own conversations, and there again once they speak while it is the one connected. Until
        then both may, each sentence given to one: the names may be two halves of one assistant, its tools connected first
        and the half that talks not yet. Only this conversation, only by speaking."""
        with self.lock:
            self._get(sid)
            self._beside(sid)
            gone = {name for name in self._clients[sid] if self._gone(sid, name)}
            if client in self._clients[sid] and client not in gone and sid not in self._before:
                return
            others = self._clients[sid] - {client}
            leaving = others - gone if listens else set()
            left, undecided = gone - {client} | leaving, others - gone - leaving
            # On disk first: what could not be written has not happened, and the next try does all of it.
            if left != self._left.get(sid, set()):
                self._keep_beside(sid, dict(left=sorted(left)), durable=True)
                self._left[sid] = left
            if client not in self._clients[sid] or client in gone:
                first = self._initial_seq[sid]
                self._clients[sid].add(client)
                self._readers[sid, client] = max(self._readers.get((sid, reader), first) for reader in (client, *others))
            group = {name: near - left for name, near in self._shares.pop(sid, {}).items() if name not in left}
            if undecided:
                self._before[sid] = undecided
                for other in undecided:
                    group.setdefault(client, set()).add(other)
                    group.setdefault(other, set()).add(client)
                self._shares[sid] = group
            else:
                self._before.pop(sid, None)
        for other in others:
            self.wake(other)

    def _whose(self, sid, client=None):
        """`client` where it hears the user in this conversation, else the assistant that does; the one it began with where
        the one it went to left nothing in it before a restart."""
        here = sorted(name for name in self._clients[sid] if not self._gone(sid, name))
        began = self._meta[sid]['client']
        return client if client in here else began if began in here else next(iter(here), began)

    def is_with(self, sid, client) -> bool:
        """Whether this assistant hears the user in this conversation."""
        with self.lock:
            return sid in self._meta and client in self._clients[sid] and not self._gone(sid, client)

    def current_for(self, client, *, hears=False) -> str | None:
        """The conversation this client's user is in: the newest one, or an older one the user spoke or
        answered in after that; what the agent or the server writes never moves the user. Until the user
        has opened a conversation or spoken on the page, it is wherever the latest work is, as before.
        With `hears`, for the assistant itself: none that went on with another one."""
        with self.lock:
            rows = [sid for sid in self._meta if client in self._clients[sid] and not (hears and self._gone(sid, client))]
            if not rows:
                return None
            if not self._chosen.intersection(rows):
                return max(rows, key=lambda sid: (self._meta[sid]['updated_at'], sid))
            return max(rows, key=lambda sid: (self._acted[sid], sid))

    def last_client(self) -> str | None:
        """The assistant the user was with last, by the kept conversations alone (after a restart nobody has called yet): of the
        one they last opened or spoke in, else of the one something happened in last, of those they have spoken in."""
        with self.lock:
            rows = [sid for sid in self._said if self._clients[sid]]
            if not rows:
                return None
            mine = self._chosen.intersection(rows)
            sid = max(mine, key=lambda sid: (self._acted[sid], sid)) if mine else max(rows, key=lambda sid: (self._meta[sid]['updated_at'], sid))
            return self._whose(sid)

    def listens_in(self, client, named=None, last=None) -> str | None:
        """The conversation a waiting agent hears: the one its user is in, also when it names another one (agents pass the
        session they worked in last, or pick one from the list, even another agent's). One of its own that it names is heard
        until the user has opened or spoken in any; what they said in it, or in the `last` one it heard, before they left comes
        first, then what they said in others since then, the earliest first."""
        with self.lock:
            rows = [sid for sid in self._meta if client in self._clients[sid] and not self._gone(sid, client)]
            if named in rows and not self._chosen.intersection(rows):
                return named
        for before in (last, named):
            if before in rows and self.unread(before, client, peek=True):
                return before
        if last in rows:
            with self.lock:
                since = sorted((self._acted[sid], sid) for sid in rows if sid in self._acted and self._acted[sid] > self._acted[last])
            for _, sid in since[:-1]:           # the newest is where the user is
                if any(row['type'] == 'message' for row in self.unread(sid, client, peek=True)):
                    return sid
        return self.current_for(client, hears=True)

    def joins(self, sid, client, other, *, shares=False):
        """This agent goes on in the conversation the user is in with `other` (maybe itself under another name), from where
        that one had read to. With `shares`, a message of the user goes to whichever of the two takes it first, and to it alone."""
        with self.lock:
            self._get(sid)
            self._clients[sid].add(client)
            first = self._initial_seq[sid]
            self._readers[sid, client] = max(self._readers.get((sid, reader), first) for reader in (client, other))
            if shares:
                group = self._shares.setdefault(sid, {})
                group.setdefault(client, set()).add(other)
                group.setdefault(other, set()).add(client)

    def known(self, sid) -> bool:
        with self.lock:
            return sid in self._meta

    def has(self, client, sid) -> bool:
        with self.lock:
            return sid in self._meta and client in self._clients[sid]

    def about_else(self, sid) -> bool:
        """Whether this conversation is kept apart from the user's others: a message in it says it is about something else."""
        with self.lock:
            return self._about_else(sid)

    def _about_else(self, sid):      # the lock is held
        return any(context.get('aside') for _, context in self._beside(sid)[0].values())

    def spoken(self, sid) -> bool:
        """Whether the user has said anything in this conversation."""
        with self.lock:
            return sid in self._said

    def wake(self, client) -> None:
        """Let this client's waits look again: its user moved to another conversation."""
        with self.lock:
            waiters = [w for sid, group in self._waiters.items() if client in self._clients[sid] for w in group]
        for loop, signal in waiters:
            try:
                loop.call_soon_threadsafe(signal.set)
            except RuntimeError:
                pass  # A closed client loop no longer needs notification.

    def wake_in(self, sid) -> None:
        """wake() for every agent of this conversation, wherever it waits."""
        with self.lock:
            clients = set(self._clients.get(sid, ()))
        for client in clients:
            self.wake(client)

    def client_of(self, sid, client) -> str | None:
        """Whose reading the page shows in this conversation: `client` where it takes part, else the assistant it was with."""
        with self.lock:
            return self._whose(sid, client)

    def history(self, client, *, limit=50, everyone=False, worked=()) -> list[dict]:
        """This client's conversations the user has spoken in, for the page: latest change first. With `everyone`, those with
        other assistants too: another one connected, or the same under another name, takes none of them off the page. `worked`
        names those with tasks in them ({id: a title}): they are listed though the user never spoke there."""
        current = self.current_for(client)
        with self.lock:
            rows = sorted((row for sid, row in self._meta.items() if (everyone or client in self._clients[sid]) and (sid in self._said or sid in worked)),
                          key=lambda r: (r['updated_at'], r['id']), reverse=True)
            return [dict(id=r['id'], title=title or 'Tasks', updated_at=r['updated_at'], current=r['id'] == current,
                         **({} if r['id'] in self._said else dict(unspoken=True)),
                         **({} if title else dict(untitled=True)),        # the page has its own word for one with no name
                         **({'aside': True} if self._about_else(r['id']) else {}))
                    for r in rows[:limit] for title in [self._titles.get(r['id']) or self._said.get(r['id']) or worked[r['id']]]]

    def read_until(self, sid, reader) -> int:
        """The last event this reader has been given; unread() moves it."""
        with self.lock:
            self._get(sid)
            return self._readers.get((sid, reader), self._initial_seq[sid])

    def give_back(self, sid, reader, after):
        """What unread() gave this reader after `after` never reached it: it is unread again."""
        with self.lock:
            self._get(sid)
            self._readers[(sid, reader)] = min(after, self._readers.get((sid, reader), after))
            if self._holds.get(sid, (None,))[0] == reader:
                del self._holds[sid]
            for other in self._shares.get(sid, {}).get(reader, ()):
                self._taken[(sid, other)] = min(after, self._taken.get((sid, other), after))

    def aside(self, sid, reader, rows) -> None:
        """The user's messages went along with an answer to something else, where they are easily missed: a program that
        reads only what it asked for, or only the beginning, never shows them to the assistant. Its next wait brings them
        once more (again)."""
        with self.lock:
            kept = {row['seq']: row for row in (*self._aside.get((sid, reader), (0, ()))[1], *rows) if row['type'] == 'message'}
            if kept:
                self._aside[sid, reader] = self.clock(), [kept[seq] for seq in sorted(kept)][-20:]

    def _drop_aside(self, sid):
        for key in [key for key in self._aside if key[0] == sid]:
            del self._aside[key]

    def again(self, sid, reader) -> list[dict]:
        """What aside() kept for this reader, given now for the last time, marked `given_before`. Not later than ASIDE_SECONDS:
        a program opened anew has the same name, and knows nothing of what the one before it did about them."""
        with self.lock:
            since, rows = self._aside.pop((sid, reader), (0, ()))
            if any(row.get('from') == 'device' for row in rows) and not self.device_may_speak():
                rows = [row for row in rows if row.get('from') != 'device']
            return [dict(row, given_before=True) for row in rows] if 0 <= self.clock() - since < ASIDE_SECONDS else []

    def holds(self, sid, reader) -> None:
        """This reader's wait took the user's message: it is the one at work on it."""
        with self.lock:
            self._holds[sid] = reader, self.clock()

    def held(self, sid, reader) -> bool:
        """Whether another one this reader shares the conversation with is at work on the user's last message there: waiting
        there says nothing of that work. Not for ever: one assistant may take it under one name and wait under the other."""
        with self.lock:
            holder, since = self._holds.get(sid, (reader, 0))
            return holder in self._shares.get(sid, {}).get(reader, ()) and self.clock() - since < HELD_SECONDS

    def stop_unheard(self, sid, client) -> bool:
        """Whether the user stopped this conversation and this agent has not been told: asked once, it has been told. Speaking
        again ends the stop, maybe before the agent makes a call that would have said so."""
        with self.lock:
            return self._stop_unheard(sid, client)

    def _stop_unheard(self, sid, client):
        stop = self._stops.get(sid)
        if stop is None or self._stops_heard.get((sid, client), 0) >= stop:
            return False
        self._stops_heard[sid, client] = stop
        self._stop_refused.pop((sid, client), None)      # a later stop, told anew
        return True

    def stop_refuses(self, sid, client, asked) -> bool:
        """stop_unheard() for a change the agent asks for (`asked`: which one): also the others it asked for together with
        it, before it could read the first refusal. One it sends again under its own ref, having read that, is taken; without a
        ref (None) it may be another of the same, a second take."""
        with self.lock:
            unheard, now = self._stop_unheard(sid, client), time.monotonic()
            if unheard:
                self._stop_refused[sid, client] = (now, set())
            since, refused = self._stop_refused.get((sid, client), (now - TOGETHER, set()))
            if now - since >= TOGETHER or asked is not None and asked in refused:
                return False
            refused.add(asked)
            return True

    def listens(self, sid, client):
        """The agent asks what the user said: what it asks for from here on is not what the stop caught."""
        with self.lock:
            self._stop_refused.pop((sid, client), None)

    def goes_on(self, sid):
        """The user lets the agent go on with what they stopped."""
        with self.lock:
            self._stops.pop(sid, None)

    def stopped(self, sid) -> bool:
        with self.lock:
            return self._get(sid)['stopped']

    def turn(self, sid) -> str | None:
        """The message the user last wrote there, '<conversation>.<seq>': what the agent works on; None before the first."""
        with self.lock:
            self._get(sid)
            said = self._turn.get(sid, (0, 0))[0]
            return f'{sid}.{said}' if said else None

    def newest_words(self, within):
        with self.lock:
            spoken = [(self._said_at[sid], sid) for sid in self._said_at if sid in self._meta]
            at, sid = max(spoken, default=('', None))
            if not sid or at < _stamp(self.clock() - within):
                return None, None, None
            said, told = (at and datetime.fromisoformat(at.replace('Z', '+00:00')).timestamp() for at in (at, self._told_at.get(sid)))
            return f'{sid}.{self._turn[sid][0]}', said, told

    def unanswered(self, sid) -> int | None:
        """The seq of the user's last message there while nothing has come after it: no answer, no step, no stop."""
        with self.lock:
            meta = self._get(sid)
            said, gave_up = self._turn.get(sid, (0, 0))
            return said if said and gave_up != said and not meta.get('stopped') and self._others_seq.get(sid, 0) < said else None

    def said_here(self, sid, client) -> str | None:
        """The message (as turn() names one) `client` works for there, when the user said all of it on this computer; else None.
        All of it: the last message and each one before it that is not over yet; what this agent was given is over once it asks
        for more itself, whoever did the work since. None too when the conversation is gone, stopped or given up.

        An agent names the conversation it works in itself, so what an agent was given in the others counts as well. Words
        from elsewhere newer than this turn: None, whether they are over or not, for only the agent says that they are.
        Older ones: None while this agent works on them. Newer words said here: theirs is the message told, so going back
        to an earlier conversation is no new turn. What another device wrote reaches an agent by other ways too (a cast card,
        a canvas, a conversation's name): None from then on, until it was given words written here since (as in may_use). A
        question agreed to on another device brings no words: it ends this sentence alone."""
        with self.lock:
            if self._device_given and self._host_given.get(sid, 0) <= self._device_given and not self._long_quiet():
                return None
            said, gave_up = self._turn.get(sid, (0, 0))
            if sid not in self._meta or sid in self._closing or self._meta[sid]['stopped'] or not said or said == gave_up:
                return None
            try:
                words = self._user_words(sid, min(self._over_for(sid, client), said - 1))
                if not words or words[-1][0] != said or not all(here for _, _, here in words):
                    return None
                since = newest = words[-1][1]
                if self._elsewhere_gone >= since:
                    return None
                told = f'{sid}.{said}'
                for other, (last, _) in self._turn.items():
                    if other == sid or other not in self._meta or not last:
                        continue
                    first = self._initial_seq.get(other, 0)
                    over = max(self._over_for(other, client), first)
                    if last <= over and self._meta[other]['updated_at'] < since:
                        continue
                    for seq, at, here in self._user_words(other, 0):
                        if seq > self._given(other):
                            break
                        if not here and (at >= since or seq > over and client in self._clients[other]):
                            return None
                        if here and at > newest:
                            newest, told = at, f'{other}.{seq}'
                where, seq = told.rsplit('.', 1)
                if self._agreed_elsewhere(sid, said) or self._agreed_elsewhere(where, int(seq)):
                    return None
            except OSError:
                return None
            return told

    def _over_for(self, sid, client):      # the lock is held
        """How far the words there are over for this agent: not those it still has itself, or one it shares them with has."""
        names = (client, *self._shares.get(sid, {}).get(client, ()))
        return min([self._over.get(sid, 0), *(self._undone[sid, name] for name in names if (sid, name) in self._undone)])

    def _agreed_elsewhere(self, sid, after):      # the lock is held
        """Whether a question asked there was agreed to since that message, and not on this computer as far as is known."""
        notes = self._beside(sid)[5]
        return any(notes.get(row['id'], set()) & {'host', 'device', 'unknown'} != {'host'} for row in self._events(sid, after, self.max_events)
                   if row['type'] == 'confirm' and row['by'] == 'user' and row['state'] == 'approved')

    def _given(self, sid):      # the lock is held
        """How far any agent was given what the user said there; what was there when FreeVideo started counts as given."""
        given = [seq for table in (self._readers, self._has) for (where, _), seq in table.items() if where == sid]
        return max([self._initial_seq.get(sid, 0), *given])

    def _user_words(self, sid, after):      # the lock is held
        """[(seq, at, whether it was sent on this computer)] of the user's messages after `after`."""
        here = self._beside(sid)[7]
        return [(row['seq'], row['at'], here.get(row['seq']) == row['at']) for row in self._events(sid, after, self.max_events)
                if row['by'] == 'user' and row['type'] == 'message']

    def abandoned(self, sid) -> bool:
        """The user gave up on the turn they last spoke in, and has not spoken since."""
        with self.lock:
            self._get(sid)
            said, gave_up = self._turn.get(sid, (0, 0))
            return gave_up > 0 and gave_up == said

    def report_stage(self, sid, key) -> None:
        _check(schema.STAGE, key)
        with self.lock:
            self._get(sid)
            self._stage[sid] = (key, self.clock())

    def stage(self, sid, *, within=STAGE_SECONDS) -> str | None:
        """The stage the agent reported, while it is recent and the turn it belongs to is still open."""
        with self.lock:
            self._get(sid)
            known = self._stage.get(sid)
            if known is None or self.clock() - known[1] > within:
                return None
            return known[0]

    def clear_stage(self, sid) -> None:
        with self.lock:
            self._stage.pop(sid, None)

    def unread(self, sid, reader: str, *, peek=False) -> list[dict]:
        """What the user wrote there that this agent has not been given; given now, unless only looked at (peek)."""
        _check(schema.string(80), reader)
        with self.lock:
            meta = self._get(sid)
            if reader in self._clients[sid] and self._gone(sid, reader):
                return []
            self._settle(sid)
            key = (sid, reader)
            after = self._readers.get(key, self._initial_seq[sid])
            if not peek:
                self._readers[key] = meta['last_seq']
            if self._user_seq.get(sid, 0) <= after:
                return []
            rows = self._with_context(sid, self._events(sid, after, self.max_events))
            taken = self._taken.get(key, 0)
            if not peek:
                for other in self._shares.get(sid, {}).get(reader, ()):
                    self._taken[(sid, other)] = meta['last_seq']
            found = [row for row in self.for_assistant(rows) if row['by'] == 'user' and (row['type'] == 'message' and row['seq'] > taken
                    or row['type'] == 'confirm' and row['state'] in ('approved', 'declined')
                    or row['type'] == 'control' and row['action'] in ('abandoned', 'retried'))]
            if not peek:
                self._heard(sid, found)
            if found:
                self._busy[sid], self._has[key] = reader, self._user_seq[sid]
                self._undone.setdefault(key, after)
            return found

    def rests(self, reader: str) -> None:
        """This reader waits for the user's next words: what it was asked before, in any conversation, is over."""
        with self.lock:
            self._rest(reader)

    def _rest(self, reader):
        for sid in [sid for sid, who in self._busy.items() if who == reader]:
            del self._busy[sid]
        for key in [key for key in self._undone if key[1] == reader]:
            del self._undone[key]
        for sid, clients in self._clients.items():
            if reader in clients:
                self._over[sid] = max(self._over.get(sid, 0), self._readers.get((sid, reader), self._initial_seq.get(sid, 0)))

    def reads(self, sid, reader: str, *, after: int, until: int, waits: bool) -> None:
        """This reader reads the conversation itself, not its inbox. Words of the user's it did not have yet are taken as
        from there; waiting for what comes after the newest of them is waiting for more."""
        with self.lock:
            newest, key = self._user_seq.get(sid, 0), (sid, reader)
            had = self._has.get(key, self._initial_seq.get(sid, 0))
            if after < newest <= until and newest > had:
                self._busy[sid], self._has[key] = reader, newest
                self._undone.setdefault(key, had)
            elif waits and newest <= after:
                self._rest(reader)

    def working(self, sid) -> bool:
        """Whether an assistant took the user's words here and has not come back for more: an answer in between (it says
        at once that it starts) does not end its turn. Kept for this run only."""
        with self.lock:
            return sid in self._busy


class Confirmations:
    """Agent operations that wait for the user's approval.

    gate() runs inside the operation before anything is saved. A request is
    identified by errors.CONFIRM, its digest; an approval lets that exact
    request through once.
    """
    def __init__(self, path: Path, sessions: Sessions):
        self.path, self.sessions = Path(path), sessions
        self.lock = threading.Lock()
        self._last = None

    def _kept(self, tries=1) -> dict:
        """What the user set; nothing for a setting never changed. Raises when the file is there and cannot be read."""
        try:
            value = json.loads(shared_file.read_text(self.path, tries=tries))
            _check(schema.confirm_settings(), value)
        except (FileNotFoundError, ValueError, SessionError):
            value = {}
        self._last = value
        return value

    def settings(self) -> dict:
        """What is in force. A file that cannot be read now counts as last read; never read yet, everything asks first."""
        try:
            kept = self._kept()
        except OSError:
            kept = self._last
            if kept is None:
                return dict(start=True, reshoot_seconds=0)
        return dict(schema.CONFIRM_DEFAULTS, **kept)

    def update(self, values: dict) -> dict:
        _check(schema.confirm_settings(), values)
        with self.lock:
            value = dict(self._kept(shared_file.TRIES), **values)   # only what was set: a default is never written down as a choice
            temporary = self.path.with_name('.' + self.path.name + '.tmp')
            temporary.parent.mkdir(parents=True, exist_ok=True)
            with temporary.open('w', encoding='utf-8') as stream:
                stream.write(json.dumps(value))
                stream.flush()
                os.fsync(stream.fileno())
            shared_file.replace(temporary, self.path)
            self._last = value
        return dict(schema.CONFIRM_DEFAULTS, **value)

    def story(self, sid, text):
        """The outline of a film that started: in the chat, where nothing asked first (the question lists it otherwise).
        A long one is several messages, a line never in two. The film is already being made: whatever fails here is only
        logged, for a caller answered with an error would start the film again."""
        try:
            if self.settings()['start']:
                return
            parts = ['']
            for line in text.split('\n'):
                line = line if len(line) <= STORY_LINE else line[:STORY_LINE - 1] + '…'
                more = parts[-1] + '\n' * bool(parts[-1]) + line
                if parts[-1] and len(more.encode('utf-8')) > STORY_BYTES:
                    parts.append(line)
                else:
                    parts[-1] = more
            for part in parts:
                self.sessions.append(sid, dict(type='message', text=part), by='agent')
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).warning('The outline of a film could not be put in its conversation', exc_info=True)

    def gate(self, action, *, by, estimate_seconds, refs, question, shape=None, beats=None):
        sid, digest = errors.SESSION.get(), errors.CONFIRM.get()
        if by != 'agent' or sid is None or digest is None:
            return
        policy = self.settings()
        if action == 'start' and not policy['start'] or action == 'reshoot' and (
                policy['reshoot_seconds'] is None or estimate_seconds is None
                or estimate_seconds < policy['reshoot_seconds']):
            return
        with self.lock:
            row = self.sessions.confirmation(sid, digest)
            if row is not None and row['state'] == 'approved' and self.sessions.use_approval(sid, row['id']):
                return
            if row is not None and row['state'] == 'declined':
                raise SessionError('declined_by_user', 'The user declined this operation')
            if row is None or row['state'] != 'asked':
                event = dict(type='confirm', id='cf' + secrets.token_hex(5), question=question, action=action,
                             refs=refs, digest=digest, state='asked')
                if estimate_seconds is not None:
                    event['estimate_seconds'] = round(estimate_seconds)
                # What is about to be made, for the card the user answers; only what is known is written.
                event.update({key: shape[key] for key in ('width', 'height', 'seconds') if shape and shape.get(key) is not None})
                if beats:
                    event['beats'] = list(beats)
                row = self.sessions.append(sid, event, by='system')
        raise SessionError('needs_confirmation', 'Waiting for the user',
                           details=[dict(confirm=row['id'], seconds=row.get('estimate_seconds'))])
