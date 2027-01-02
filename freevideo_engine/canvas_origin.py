"""Which words on the canvases and in the edits another device wrote.

The open pages of other devices may change a canvas or an edit although nobody at this computer has let them talk to the
assistant, and an assistant works from what the cards and the clips say. So the words themselves are remembered (a digest of each, never the
text): a card copied, taken back or restored still says them, one the person here has rewritten does not. An assistant
that is given any of them has heard another device (agent/canvas.py, agent/routes.py). The files and the trigger words
other devices add go by the same rule, and so does what an assistant writes while it follows another device (FOLLOWS):
read again in another conversation, it is still that device's wish."""
import contextlib
import contextvars
import functools
import hashlib
import logging
import re
import sqlite3

from . import proxy_identity

# Set while a request of another device is answered (asked_by), and while words made from a device's are written.
DEVICE = contextvars.ContextVar('freevideo_canvas_device', default=False)
# [True] while a request of an assistant is answered that last heard another device, not the person here (agent/routes.py);
# emptied with the request, for work it leaves behind goes by the words it is made from. Of words only: DEVICE alone says
# whose a task is.
FOLLOWS = contextvars.ContextVar('freevideo_canvas_follows', default=())
log = logging.getLogger(__name__)
MOST = 50_000           # 16 bytes each; past it every word counts as a device's
FULL = b''

# Names the canvas gives its own things, and what is not text for anybody: no words, unless one is a sentence (says).
NAMES = {'id', 'type', 'current', 'card', 'cards', 'port', 'use', 'job', 'sig', 'flag', 'color', 'size', 'shape', 'segment', 'production', 'shot'}
# Settings with a list of values to choose from: what looks like one of those is no message, another text there is.
CHOICES = {'quality', 'pass', 'aspect', 'aspect_before', 'step_cache', 'upscale_factor', 'mode', 'seed_after', 'model', 'tier', 'empty', 'ref'}
CHOICE = re.compile(r'[A-Za-z0-9._:/+-]{1,24}|(?:job|work|cast|input|image|import):[A-Za-z0-9._:/-]{1,160}')
# In an edit most fields are its own names and settings: these are the ones people write in, in any other a text of one
# plain word is none.
WRITTEN = {'text', 'note', 'name', 'made_text', 'title', 'prompt'}
PLAIN = re.compile(r'[A-Za-z0-9._:/+#-]+')
# Our own names of three words and more, for says.
OURS = {'first_frame_reference', 'image_reference_room', 'estimated_wait_seconds', 'loras_left_out', 'open_in_comfy', 'prompt_fallback_code',
        'master_peak_db', 'qwen-image-2.1-turbo', 'moss-image-sft', 'minimax-h3-image'}
PAGE_ID = re.compile(r'(?:[a-z]|join-)(?=[a-z]*[0-9])[k-p][0-9a-z]{7}[0-9a-z]{1,8}')         # app/src/core/ops.ts newId: the time, then eight letters
# What the person sees on the card, so that somebody who rewrites it has read it.
SHOWN = {'title', 'text', 'note', 'prompt', 'style', 'framing', 'camera', 'sound', 'lines', 'who', 'names', 'loras', 'name', 'ref'}


def wrote():
    """Whether what is written now goes by another device's words."""
    return DEVICE.get() or bool(FOLLOWS.get())


@contextlib.contextmanager
def asked_by(request):
    """What is written meanwhile is written by the device `request` comes from, if it comes from another one."""
    with written_by(proxy_identity.other_device(request)):
        yield


@contextlib.contextmanager
def written_by(device):
    """The same for something asked for earlier: `device`, whether another one asked."""
    before = DEVICE.set(device)
    try:
        yield
    finally:
        DEVICE.reset(before)


@contextlib.contextmanager
def made_from(store, texts):
    """What is written meanwhile is made of `texts` alone: it is another device's when one of those is, whoever asked."""
    before, follows = DEVICE.set(store.from_devices(list(texts))), FOLLOWS.set(())
    try:
        yield
    finally:
        DEVICE.reset(before)
        FOLLOWS.reset(follows)


def shelf():
    """The canvases, whose database remembers the words; None while they are not there."""
    from . import host
    return getattr(getattr(host.server(), '_freevideo_canvas', None), 'store', None)


def named(*names):
    """Another device gave a file one of these names, or wrote these trigger words: remembered when one is a sentence."""
    names = [name for name in names if isinstance(name, str) and says(re.sub(r'\s+', '-', name.strip()))]
    store = shelf() if names and wrote() else None
    if store is not None:
        store.device_wrote([*names, *(name.strip() for name in names)])      # some are kept without the spaces around them


def shortened(before, after):
    """`after` is `before` as we cut or numbered it for a name: another device's words stay another device's."""
    store = shelf() if after and after != before else None
    if store is not None and store.from_devices([before]):
        store.device_wrote([after])


def said(value):
    """An assistant wrote `value`, a story or a name: remembered when it follows another device."""
    store = shelf() if wrote() else None
    if store is not None:
        store.device_wrote(words(value, edit=True))


def edit(before, after, *, own, kept):
    """An edit is saved, `before` (None for a new one) as `after`. Called once before it is kept, which remembers what is
    written, and once after it is (kept), which forgets what the person here has rewritten. own: as in Origins.changed."""
    device, store = wrote(), shelf()
    if store is None or kept == (device or own):       # a device's and an assistant's words before, what is rewritten here after
        return
    try:
        store.edit_changed(before, after, device=device, own=own, kept=kept)
    except sqlite3.Error as error:
        if device and not kept:         # not kept without it: the page saves again
            raise OSError('The origin of the words could not be kept') from error
        log.warning('The origin of the words of an edit could not be kept: %s', type(error).__name__)


def mark(text):
    return hashlib.sha256(text.encode('utf-8', 'surrogatepass')).digest()[:16]


@functools.lru_cache(8192)
def says(name):
    """Whether a name - of a file, a card, a choice - is a sentence: three words or more, or anything but plain letters."""
    from .agent.errors import ERRORS
    if name in OURS or name in ERRORS or PAGE_ID.fullmatch(name):
        return False
    if not name.isascii() or re.search(r'\s', name):
        return True
    count = 0
    for run in re.split(r'[^A-Za-z0-9]+', re.sub(r'\.[A-Za-z0-9]{1,11}$', '', name.split(':', 1)[-1].replace('FreeVideo', ''))):
        mixed = re.search(r'[0-9]', run)
        if mixed and re.fullmatch(r'[0-9a-f]{6,}', run):
            continue
        for word in re.findall(r'[A-Z]+(?![a-z])|[A-Z]?[a-z]+', run):
            if len(word) >= (3 if mixed else 2):
                count += 3 if len(word) >= 12 else 1        # several written together
    return count >= 3


def words(value, key=None, shown=False, edit=False):
    """{text: whether the card shows it} of a card, a note, a list of segments or settings, the names of settings included.
    edit: of a part of an edit."""
    found = {}

    def plain(text, key):
        if edit:
            return key not in WRITTEN and PLAIN.fullmatch(text) and not says(text)
        return (key in NAMES or key in CHOICES and CHOICE.fullmatch(text)) and not says(text)

    def add(text, seen):
        found[text] = found.get(text, False) or seen

    def read(value, key, shown):
        if isinstance(value, dict):
            for name, item in value.items():
                if re.search(r'[^A-Za-z0-9_.:-]', name) or len(name) > 64 or says(name):
                    add(name, False)
                read(item, name, shown or name in SHOWN)
        elif isinstance(value, (list, tuple)):
            for item in value:
                read(item, key, shown)
        elif isinstance(value, str) and value.strip() and not plain(value, key):
            add(value, shown)
    read(value, key, shown)
    return found


def every(value):
    """Every text in an answer, the names of its fields included."""
    found, left = set(), [value]
    while left:
        value = left.pop()
        if isinstance(value, dict):
            found.update(value)
            left.extend(value.values())
        elif isinstance(value, (list, tuple)):
            left.extend(value)
        elif isinstance(value, str):
            found.add(value)
    return found


def feeding(document, card):
    """`card` and every card whose words reach it through links."""
    into = {}
    for link in document['links'].values():
        into.setdefault(link['to']['card'], set()).add(link['from']['card'])
    found, left = set(), [card]
    while left:
        card = left.pop()
        if card not in found:
            found.add(card)
            left.extend(into.get(card, ()))
    return [document['cards'][name] for name in found if name in document['cards']]


def each(values):
    """{(area, id): value} with the groups of cards one by one, as the canvas keeps them in a list."""
    groups = values.get(('segments', None))
    if not isinstance(groups, list):
        return values
    return {**{place: value for place, value in values.items() if place != ('segments', None)},
            **{('segments', row.get('id')): row for row in groups}}


def places(record):
    """{place: its words} of an edit: every clip and marker by itself, then what belongs to the whole of it."""
    if record is None:
        return {}
    found = {('markers', row['frame']): words(row, edit=True, shown=True) for row in record.get('markers') or ()}
    for track in record.get('tracks') or ():
        for clip in track['clips']:
            found['clips', clip['id']] = words(clip, edit=True)
    found['name', None] = words(record.get('name'), 'name', shown=True, edit=True)
    rest = {name: value for name, value in record.items() if name not in ('id', 'name', 'tracks', 'markers')}
    rest['tracks'] = [{name: value for name, value in track.items() if name != 'clips'} for track in record.get('tracks') or ()]
    found['rest', None] = words(rest, edit=True)
    return found


class Origins:
    """The remembered words, in the canvases' own database; called under the store's lock."""
    def __init__(self, db):
        self.db = db

    def any(self):
        return self.db.execute('SELECT 1 FROM device_words LIMIT 1').fetchone() is not None

    def known(self, texts):
        """Those of `texts` another device wrote."""
        texts = [text for text in texts if text]
        if not texts or not self.any():
            return set()
        if self.db.execute('SELECT 1 FROM device_words WHERE mark = ?', (FULL,)).fetchone():
            return set(texts)
        marks, found = {mark(text): text for text in texts}, set()
        rows = list(marks)
        for at in range(0, len(rows), 500):
            part = rows[at:at + 500]
            found.update(marks[row] for row, in self.db.execute(
                'SELECT mark FROM device_words WHERE mark IN (%s)' % ','.join('?' * len(part)), part))
        return found

    def add(self, texts):
        texts = [text for text in texts if text]
        if not texts:
            return
        self.db.executemany('INSERT OR IGNORE INTO device_words VALUES (?)', [(mark(text),) for text in texts])
        if self.db.execute('SELECT count(*) FROM device_words').fetchone()[0] > MOST:
            self.db.execute('INSERT OR IGNORE INTO device_words VALUES (?)', (FULL,))

    def drop(self, texts):
        self.db.executemany('DELETE FROM device_words WHERE mark = ?', [(mark(text),) for text in texts if text])

    def changed(self, before, after, document, *, device, own):
        """A change was made: `before` and `after` {(area, id): value or None}, `document` as it is now. device: another
        device wrote it. own: nobody at a page wrote it (an assistant, or FreeVideo itself)."""
        before, after = ({place: value and words(value) for place, value in each(values).items()} for values in (before, after))
        if device:
            new = self.new(before, after)
            if new:     # what the canvas said already was written then: a card copied here is no new text of the device's
                for area in ('cards', 'trash', 'notes'):
                    for name, value in document.get(area, {}).items():
                        if new and (area, name) not in after:
                            new -= words(value).keys()
            self.add(new)
        else:
            self.rewritten(before, after, own)

    @staticmethod
    def new(before, after):
        """The texts of `after` that are not in `before`, both {place: {text: shown} or None}."""
        old = {text for said in before.values() for text in said or ()}
        return {text for said in after.values() for text in said or ()} - old

    def rewritten(self, before, after, own):
        """The places that say something else now, by the person here or (own) by nobody at a page."""
        if not self.known({text for said in before.values() for text in said or ()}):
            return
        for place, now in after.items():
            was = before.get(place)
            if was is None or now is None:
                continue
            if own:         # rewritten from what the card said
                if self.known(was):
                    self.add(set(now) - set(was))
            elif {text for text, seen in now.items() if seen} != {text for text, seen in was.items() if seen}:
                self.drop(text for text, seen in now.items() if seen)
