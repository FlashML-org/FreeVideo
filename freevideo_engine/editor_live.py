"""An assistant works on an edit that is open on the page: the page hears each change, the whole of what one sentence did
can be taken back, and what the person has in hand stays theirs.

Every writer of an edit goes through comfy_editor.save, which calls here: `checked` before a change is kept, `saved` after.
The sentence an assistant works on is in TURN; the page's own save says PERSON. What a job of that sentence made (music, a
generated part, separated sound) is put in its place as part of the same sentence, also long after it (`delivering`).

- The page listens on GET /freevideo/editor/live?id=<edit>: {type: 'saved', revision, turn?, clips, removed} for each change,
  whoever made it (it reads the edit then); {type: 'turn', turn, work} for how far a sentence is (canvas_working), which `hello`
  has too, with the sentences of the last versions; {type: 'step', turn, doing, clip?, at?} for what the assistant is at;
  and {type: 'unread', turn, clips} for clips whose file could not be read (`hello` has them as `unread`).
- Before the first change of a sentence, the edit as it was is kept beside it (before/<sentence>.json, the last KEPT). It
  comes back as a new version while nobody else changed the edit, neither since nor in between (`undo`); otherwise the page's
  own history has the steps.
- A clip the person has in hand, or changed since the sentence was said, is not changed by it. A clip that only moves along
  because one before it got shorter is not changed in this sense.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import re
import threading
import time
import weakref
from copy import deepcopy

from .canvas_store import TURN, TURN_NAME       # the sentence an assistant works on, the same on the canvas

PERSON = contextvars.ContextVar('freevideo_edit_person', default=False)     # the page saves what the person did
DELIVERED = contextvars.ContextVar('freevideo_edit_delivered', default=False)       # a finished job is put in its place
EDIT = re.compile(r'e-[0-9a-f]{32}')
TOLD_AGAIN = 50             # the last versions of an edit whose sentence is told to a page that comes back
KEPT = 20                   # sentences whose edit as it was before is kept, for each edit
CLIPS_TOLD = 200
HAND_TTL = 30.0             # seconds a clip stays in hand without being told again
SENTENCES_KEPT = 200
MAX_SOCKETS = 64
MOVED = ('start',)          # what changes on a clip that only moves along
JOBS = ('pending', 'reason', 'job')         # how far the job of a clip is


class InHand(Exception):
    """The change touches clips that are the person's now."""

    def __init__(self, clips):
        super().__init__('The user has these clips in hand')
        self.clips = clips


@contextlib.contextmanager
def delivering(turn):
    """What a job made is put into the edit: the version is of the sentence the job was asked for in, None for no sentence.
    It goes where it was meant to go, whatever the person changed since: the page joins it with theirs."""
    asked, delivered = TURN.set(turn), DELIVERED.set(True)
    try:
        yield
    finally:
        DELIVERED.reset(delivered)
        TURN.reset(asked)


def clips_of(project):
    return {clip['id']: clip for track in project.get('tracks', ()) for clip in track['clips']}


def made(old, new):
    """Whether what changed on a clip is its job's doing, which the page may write down as well: how far it is, and what it
    made. A part that failed or was stopped is the person's to change."""
    if not old or not old.get('job'):
        return False
    rest = lambda clip: {key: value for key, value in clip.items() if key not in JOBS}
    return old.get('pending') in ('queued', 'running') or rest(old) == rest(new)


def changes(before, after):
    """(changed, moved, removed): ids of clips that are new or other than they were, that only stand elsewhere, and that are gone."""
    old, new = clips_of(before or {}), clips_of(after)
    still = lambda clip: {key: value for key, value in clip.items() if key not in MOVED}
    changed = [name for name, clip in new.items() if name not in old or still(old[name]) != still(clip)]
    moved = [name for name, clip in new.items() if name in old and name not in changed and old[name] != clip]
    return changed, moved, [name for name in old if name not in new]


class Live:
    def __init__(self, clock=time.monotonic):
        self.clock, self.lock, self.loop = clock, threading.RLock(), None
        self.sockets = {}           # edit -> the pages that have it open
        self.work = {}              # edit -> {turn, work}: how far the newest sentence is, for a page that comes back
        self.said = {}              # sentence -> when it was said
        self.unread_of = {}         # sentence -> clips whose file could not be read
        self.touched = {}           # edit -> {clip: when the person last changed it}
        self.made_for = {}          # edit -> {revision: the sentence it was made for}, the last ones
        self.hands = {}             # edit -> {clip: until when it is in the person's hand}

    # Told to the pages ------------------------------------------------------------------------------------
    def publish(self, identity, message):
        """To every page that has the edit open. Callable from any thread."""
        loop = self.loop
        if loop is None or loop.is_closed() or not self.sockets.get(identity):
            return
        loop.call_soon_threadsafe(lambda: loop.create_task(self._send(identity, message)))

    async def _send(self, identity, message):
        text = json.dumps(message, ensure_ascii=False, separators=(',', ':'))
        for socket in list(self.sockets.get(identity) or ()):
            try:
                if not socket.closed:
                    await socket.send_str(text)
            except (ConnectionError, RuntimeError):
                pass

    def turn(self, identity, message):
        """What canvas_working tells about a sentence said at this edit: the same messages as on a canvas."""
        if message.get('type') == 'turn':
            with self.lock:
                self.work.pop(identity, None)
                self.work[identity] = {key: message[key] for key in ('turn', 'work', 'missing') if key in message}
                while len(self.work) > SENTENCES_KEPT:
                    self.work.pop(next(iter(self.work)))
        self.publish(identity, message)

    def step(self, identity, turn, doing, clip=None, at=None):
        self.publish(identity, dict(type='step', turn=turn, doing=doing, **({'clip': clip} if clip else {}), **({'at': at} if at is not None else {})))

    def unread(self, identity, turn, clips):
        """The assistant of `turn` met clips that cannot be read; each is told of once."""
        with self.lock:
            known = self.unread_of.setdefault(turn, [])
            new = [clip for clip in clips if clip not in known][:CLIPS_TOLD]
            known.extend(new)
            while len(self.unread_of) > SENTENCES_KEPT:
                self.unread_of.pop(next(iter(self.unread_of)))
        if new:
            self.publish(identity, dict(type='unread', turn=turn, clips=new))

    def at(self, identity):
        """How far the newest sentence is, for a page that comes back."""
        with self.lock:
            row = self.work.get(identity, {})
            unread, kept = self.unread_of.get(row.get('turn')), self.made_for.get(identity)
            return dict(row, **({'unread': list(unread)} if unread else {}), **({'versions': [list(one) for one in kept.items()]} if kept else {}))

    # The person's side ------------------------------------------------------------------------------------
    def wrote(self, turn):
        """The person said `turn` now: what they change from here on is not changed by it."""
        with self.lock:
            self.said[turn] = self.clock()
            while len(self.said) > SENTENCES_KEPT:
                self.said.pop(next(iter(self.said)))

    def hold(self, identity, clips, ttl=HAND_TTL):
        """The clips the person is dragging, trimming or typing in now; an empty list lets go."""
        until = self.clock() + min(HAND_TTL, max(0.0, float(ttl)))
        with self.lock:
            self.hands[identity] = {clip: until for clip in clips}

    def theirs(self, identity, turn):
        with self.lock:
            now, since = self.clock(), self.said.get(turn)
            held = {clip for clip, until in self.hands.get(identity, {}).items() if until > now}
            return held | ({clip for clip, at in self.touched.get(identity, {}).items() if at >= since} if since is not None else set())

    # Called by comfy_editor.save --------------------------------------------------------------------------
    def checked(self, before, after, keep):
        """Before `after` replaces `before`: refused when it touches what is the person's; keep(turn, before) for each change of a sentence."""
        turn = TURN.get()
        if turn is None or before is None:
            return None
        if not DELIVERED.get():
            changed, _, removed = changes(before, after)
            theirs = self.theirs(after['id'], turn) & {*changed, *removed}
            if theirs:
                raise InHand(sorted(theirs))
        return keep(turn, before)

    def saved(self, before, after):
        turn, identity = TURN.get(), after['id']
        changed, moved, removed = changes(before, after)
        if PERSON.get() and before is not None:
            # The page puts a generated part in its place as well: that is the job's doing, not the person's.
            old, new = clips_of(before), clips_of(after)
            theirs = [clip for clip in changed if not made(old.get(clip), new[clip])] + removed
            with self.lock:
                touched, now = self.touched.setdefault(identity, {}), self.clock()
                touched.update((clip, now) for clip in theirs)
                for clip in list(touched)[:-2000]:
                    del touched[clip]
        if turn:
            with self.lock:
                kept = self.made_for.setdefault(identity, {})
                kept[after['revision']] = turn
                for old in list(kept)[:-TOLD_AGAIN]:
                    del kept[old]
        self.publish(identity, dict(type='saved', revision=after['revision'], clips=(changed + moved)[:CLIPS_TOLD], removed=removed[:CLIPS_TOLD],
                                    **({'turn': turn} if turn else {})))


LIVE = Live()


# The edit as it was before a sentence --------------------------------------------------------------------------
def _before(folder, turn):
    if not isinstance(turn, str) or not TURN_NAME.match(turn):
        raise ValueError('Invalid sentence')
    return folder / 'before' / (turn + '.json')


def keep_before(folder, turn, project, write, last=None):
    """`project` as it was before the first change of `turn`; a second change of the same sentence keeps the first. `last` is
    the sentence the version now being replaced was made for: another, or nobody's, and the first is not whole any more, for it
    lacks what somebody else did in between. Returns the file when it was made now: it goes again when the change fails."""
    path = _before(folder, turn)
    if path.is_file():
        if last != turn:
            write(path, dict(turn=turn, mixed=True))
        return None
    path.parent.mkdir(exist_ok=True)
    write(path, dict(turn=turn, project=project))
    kept = sorted(path.parent.glob('*.json'), key=lambda file: file.stat().st_mtime_ns)
    for old in kept[:-KEPT]:
        old.unlink(missing_ok=True)
    return path


def _whole(root, identity):
    """`undo`: the sentence the newest version was made for, while it can be taken back (a page that was reloaded offers it)."""
    from . import comfy_editor
    turn = comfy_editor.last_turn(root, identity)
    if not turn:
        return {}
    try:
        kept = comfy_editor._read_json(_before(comfy_editor._project_path(root, identity).parent, turn), comfy_editor.PROJECT_BYTES + 1024)
    except (OSError, ValueError):
        return {}
    return {} if kept.get('mixed') else dict(undo=turn)       # with somebody else's change in between it would be refused


def undo(root, identity, turn):
    """Take back all that `turn` did, as one new version. Refused (409) once anyone else changed the edit, since or in between."""
    from . import comfy_editor
    folder = comfy_editor._project_path(root, identity).parent
    path = _before(folder, turn)
    if not path.is_file():
        raise FileNotFoundError('Nothing of this sentence is kept')
    kept = comfy_editor._read_json(path, comfy_editor.PROJECT_BYTES + 1024)
    now = comfy_editor.load(root, identity)['project']
    if kept.get('mixed') or comfy_editor.last_turn(root, identity) != turn:
        raise comfy_editor.Conflict(now['revision'], identity)
    person = PERSON.set(True)       # taken back by hand: the sentence does not do it once more
    try:
        return comfy_editor.save(root, dict(deepcopy(kept['project']), id=identity, revision=now['revision']))
    finally:
        PERSON.reset(person)


def register(endpoint, server, root, body, headers, local):
    """The page's routes: listen, hold clips, take a sentence back."""
    from aiohttp import web

    @server.routes.get('/freevideo/editor/live')
    async def live(request):
        if not local(request):
            return web.json_response(dict(error='Local page required'), status=403, headers=headers)
        from aiohttp import WSMsgType
        from . import comfy_editor
        identity = request.query.get('id', '')
        try:
            found = await asyncio.to_thread(comfy_editor.load, root(), identity)
        except (OSError, ValueError):
            return web.json_response(dict(error='Editor item unavailable'), status=404, headers=headers)
        if sum(len(group) for group in LIVE.sockets.values()) >= MAX_SOCKETS:
            return web.json_response(dict(error='Too many open edits'), status=503, headers=headers)
        LIVE.loop = asyncio.get_running_loop()
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=4096)
        await ws.prepare(request)
        group = LIVE.sockets.setdefault(identity, weakref.WeakSet())
        group.add(ws)
        try:
            # Told after joining: a change saved in between is either in this revision or told on its own.
            found = await asyncio.to_thread(comfy_editor.load, root(), identity)
            await ws.send_json(dict(type='hello', revision=found['project']['revision'], **LIVE.at(identity),
                                    **await asyncio.to_thread(_whole, root(), identity)))
            async for message in ws:
                if message.type == WSMsgType.TEXT and message.data == 'ping':
                    await ws.send_str('{"type":"pong"}')
                elif message.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                    break
        except (OSError, ValueError):
            pass                    # deleted meanwhile
        finally:
            group.discard(ws)
            if not group and LIVE.sockets.get(identity) is group:
                del LIVE.sockets[identity]
        return ws

    @endpoint('post', '/freevideo/editor/project/hands')
    async def hands(request):
        value = await body(request)
        clips = value.get('clips')
        if not isinstance(clips, list) or len(clips) > CLIPS_TOLD or not all(isinstance(clip, str) and len(clip) <= 80 for clip in clips):
            raise ValueError('Invalid clips')
        LIVE.hold(str(value.get('id')), clips)
        return web.json_response(dict(ok=True), headers=headers)

    @endpoint('post', '/freevideo/editor/project/undo-sentence')
    async def undo_sentence(request):
        value = await body(request)
        return web.json_response(dict(project=await asyncio.to_thread(undo, root(), value.get('id'), value.get('turn'))), headers=headers)
