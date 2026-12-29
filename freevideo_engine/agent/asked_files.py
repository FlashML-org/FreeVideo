"""A file of this computer an assistant wants to bring into FreeVideo, once it has heard another device: the person here
is asked (sessions.may_use says when). Told apart by its content, not by the name or folder the assistant gives.

Nothing of the file is kept while it waits, only what the person needs to see what it is, in memory: a picture, some
frames of a video, the beginning of its sound. The assistant waits for the person meanwhile: that wait ends with the
answer (told), and it sends the file again once it may.
"""
import logging
import secrets
import tempfile
import threading
import time
from pathlib import Path

ASKED_SECONDS = 300             # an assistant that still wants it sends it again
REFUSED_SECONDS = 600           # as long, a no to this content holds, for whatever conversation it is sent again
NOES = 3                        # so many in a row, and nothing is asked for as long
LOOKED_SECONDS = 30             # a page looked at on this computer asks what waits every 20 s, or more often (app/src/phone/asking.ts)
TOLD_SECONDS = 600              # so long an answer is kept for an assistant that is at something else
MOST = 8
SIDE, FRAMES, HEARD_SECONDS = 960, 4, 20


def shown(path, info):
    """What the person sees and hears of it: {'picture': JPEG, 'sound': WAV}, each when it has one."""
    from . import media
    found = {}
    with tempfile.TemporaryDirectory(prefix='freevideo-asked-') as folder:
        picture, sound = Path(folder) / 'picture.jpg', Path(folder) / 'sound.wav'
        if info['kind'] == 'image':
            with media.open_picture(path) as image:
                image = image.convert('RGB')
                image.thumbnail((SIDE, SIDE))
                media._save(image, picture, 'JPEG', quality=85)
        elif info['kind'] == 'video':
            media.contact_sheet(path, picture, count=FRAMES, columns=2, width=SIDE)
        if info['kind'] == 'audio' or info.get('has_audio'):
            media.trim_audio(path, sound, 0, HEARD_SECONDS)
        for name, each in (('picture', picture), ('sound', sound)):
            if each.exists():
                found[name] = each.read_bytes()
    return found


class Asked:
    def __init__(self, sessions, *, clock=time.monotonic):
        self.sessions, self.clock = sessions, clock
        self._waiting, self._refused, self._looked = {}, {}, None
        self._answers = {}      # what came of a question, until its file is sent again
        self._noes = []         # when the last ones were said, none since a yes
        self._lock = threading.Lock()

    def _sweep(self):
        now = self.clock()
        self._ends([key for key, row in self._waiting.items() if now - row['at'] >= ASKED_SECONDS], 'no_answer')
        self._waiting = {key: row for key, row in self._waiting.items() if self.sessions.known(key[0])}
        self._answers = {key: row for key, row in self._answers.items() if now - row['at'] < TOLD_SECONDS and self.sessions.known(key[0])}
        self._refused = {digest: at for digest, at in self._refused.items() if now - at < REFUSED_SECONDS}
        self._noes = [at for at in self._noes if now - at < REFUSED_SECONDS]

    def _ends(self, keys, answer):
        for key in keys:
            row = self._waiting.pop(key)
            self._answers[key] = dict(session=row['session'], name=row['name'], answer=answer, at=self.clock(), to=set())

    def _no(self, digest):
        return digest in self._refused or len(self._noes) >= NOES

    def ask(self, sid, digest, *, name, size, info, path):
        """'' when it may be used; otherwise why not: 'refuse', 'full' (too many wait), 'closed' (no page is looked at on
        this computer) or 'ask'. The person is asked once, however often it is sent."""
        with self._lock:
            self._sweep()
            self._answers.pop((sid, digest), None)      # sent again, it is told by what this answers
        if self.sessions.may_use(sid, digest):
            return ''
        if sid is None:
            return 'ask'
        key = sid, digest
        with self._lock:
            self._sweep()
            if self._no(digest):
                return 'refuse'
            known = key in self._waiting
            if not known and len(self._waiting) >= MOST:
                return 'full'
        parts = None if known else {}
        if not known:
            try:
                parts = shown(path, info)
            except Exception as error:  # noqa: BLE001 - asked all the same, and the page says there is nothing to see
                logging.getLogger(__name__).warning('[FreeVideo] A file that waits for an answer could not be shown (%s)', type(error).__name__)
        with self._lock:
            self._sweep()
            if key in self._waiting:
                self._waiting[key]['at'] = self.clock()
            elif self._no(digest):
                return 'refuse'
            elif parts is None or len(self._waiting) >= MOST:       # it was answered or went away meanwhile
                return '' if self.sessions.may_use(sid, digest) else 'full'
            else:
                self._waiting[key] = dict(id=secrets.token_hex(16), at=self.clock(), session=sid, name=name, size=size,
                                          kind=info['kind'], seconds=info.get('seconds'), parts=parts)
            seen = self._looked is not None and self.clock() - self._looked <= LOOKED_SECONDS
            return 'ask' if seen else 'closed'

    def waiting(self):
        """For the page on this computer: what waits for an answer, the first asked first."""
        with self._lock:
            self._looked = self.clock()
            self._sweep()
            return [dict({name: row[name] for name in ('id', 'session', 'name', 'size', 'kind', 'seconds')}, shows=sorted(row['parts']))
                    for row in self._waiting.values()]

    def part(self, id, name):
        with self._lock:
            self._sweep()
            return next((row['parts'].get(name) for row in self._waiting.values() if row['id'] == id), None)

    def answer(self, id, allow):
        """Whether it still waited for this answer."""
        with self._lock:
            self._sweep()
            key = next((key for key, row in self._waiting.items() if row['id'] == id), None)
            if key is None:
                return False
            if allow:
                self.sessions.let_use(*key)
                self._noes = []
                answered = [key]
            else:
                self._refused[key[1]] = self.clock()
                self._noes.append(self.clock())
                answered = [other for other in self._waiting if len(self._noes) >= NOES or other[1] == key[1]]
            self._ends(answered, 'allowed' if allow else 'refused')
        for sid in {other[0] for other in answered}:
            self.sessions.wake_in(sid)
        return True

    def told(self, client, *, peek=False):
        """What came of this assistant's questions, in whatever conversation of its own, each once: {session, name, answer}."""
        with self._lock:
            self._sweep()
            rows = [row for row in self._answers.values() if client not in row['to'] and self.sessions.is_with(row['session'], client)]
            if not peek:
                for row in rows:
                    row['to'].add(client)
            return [{name: row[name] for name in ('session', 'name', 'answer')} for row in rows]

    def drop(self, sid):
        """The person stopped this conversation: what it asked for is asked no more."""
        with self._lock:
            self._waiting = {key: row for key, row in self._waiting.items() if key[0] != sid}
            self._answers = {key: row for key, row in self._answers.items() if key[0] != sid}
