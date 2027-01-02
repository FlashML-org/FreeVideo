"""The private folder as the page knows it: works with a name, a picture and their files, over private_vault's sealed files.

A work is one sealed record and the sealed files it names. There is no list of works on disk: once the folder is unlocked the
records are found by opening every file of a record's size, and are kept in memory until it is locked. A record is replaced by
a newer one put beside it and the older removed after, so a power loss leaves one or both, and the newer counts.

The password is asked for by `unlock`; how often it was wrong is counted on disk before it is tried, so neither another page
nor a restart starts the count anew. That slows somebody at this computer, not somebody who took the files along: against
that only the password's length helps.

What is read here was sealed with the open half of the keys, which anybody with access to the disk can do: a name or a prompt
is somebody's text, never a path and never page code.
"""
import contextlib
import json
import logging
import math
from pathlib import Path
import re
import secrets
import threading
import time

from . import private_vault as vaults, shared_file
from .long_paths import io_path

STATE = 'state.json'
# A record is a sealed file of one piece that begins with {"private_work":. Later versions must keep to both: by these an earlier one
# knows their works, which it cannot open, from files that belong to nothing and go after ORPHAN_SECONDS.
RECORD_FILE = vaults.HEAD + vaults.PIECE + vaults.TAG
KINDS = ('film', 'picture', 'sound')
# What a file of a work may be shown as. Anything else is not served.
TYPES = {'video/mp4', 'image/png', 'image/jpeg', 'image/webp', 'image/gif', 'audio/wav', 'audio/mpeg', 'audio/mp4'}
SHOWN = ('id', 'kind', 'name', 'prompt', 'width', 'height', 'seconds', 'made_at', 'favourite')
FREE_TRIES, LONGEST_WAIT = 5, 60
DELETED_SECONDS = 30 * 24 * 3600
IDENTITY = re.compile('[0-9a-f]{32}')
AGAIN_SECONDS = 5.          # new keys, while a file is being put in or is held by another program
UNNAMED = 'unnamed.json'        # {a file no record names: when it was first seen without one}
ORPHAN_SECONDS = 48 * 3600.     # after that it is taken for the rest of something cut off
FILE = 'file/'              # roles of what else lay in an ordinary work's folder: kept for moving it out again, never shown
NAME, PROMPT = 200, 20000   # characters
# Long enough and still the first to be tried.
COMMON = {'1234567890', '0123456789', '0987654321', '9876543210', '12345678910', '1234567891', '123456789a', 'a123456789', 'password12',
          'password123', 'password1234', 'passw0rd123', 'qwertyuiop', 'qwerty12345', 'qwerty123456', '1q2w3e4r5t', 'q1w2e3r4t5',
          'abcdefghij', 'abcd123456', 'abc1234567', 'iloveyou12', 'iloveyou123', 'woaini1314', 'woaini520', 'woaini1314520', '5201314520',
          'freevideo1', 'freevideo123', 'letmein123', 'welcome123', 'administrator', 'asdfghjkl;', 'asdfghjkl1', 'zxcvbnm123'}


class Refused(Exception):
    """`error` is the word the page knows; `wait` seconds before another password is looked at; `what` part of a request it is."""

    def __init__(self, error, wait=None, what=None, count=None):
        super().__init__(error)
        self.error, self.wait, self.what, self.count = error, wait, what, count


class Newer(vaults.Damaged):
    """The record of a work a later version put in: that version opens it."""


def _acceptable(password):
    try:
        text = vaults._password(password)
    except ValueError:
        raise Refused('unusable') from None
    if len(text) < vaults.MIN_LENGTH:
        raise Refused('short')
    if len(text) > 1000:
        raise Refused('long')
    if text.lower() in COMMON or len(set(text)) < 3:
        raise Refused('common')


def _words(text, most):
    """At most so many characters, and only such as can be stored: half of a pair becomes a question mark."""
    return str(text)[:most].encode('utf-8', 'replace').decode('utf-8')


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


class Folder:
    def __init__(self, root, *, clock=time.time, changed=lambda: None):
        """`changed` is called, from any thread, when the pages should ask again: locked, unlocked, switched."""
        self.root, self.clock, self.changed = Path(root), clock, changed
        self.vault = vaults.Vault(self.root)
        self._lock = threading.RLock()
        self._password_turn = threading.Lock()      # one password is worked on at a time: each takes 128 MB
        self._works, self._damaged = None, 0        # {id: (sealed file's name, record)} while unlocked
        self._unread = set()                        # files another program holds just now: read later
        self._dropped = set()                       # works removed since the start: an older record read later brings none back
        self._leaving = set()                       # works being moved out
        self._load_turn, self._coming = threading.Lock(), None      # what is put in while the records are read
        self._putting = 0                           # works being put in now
        self._opened = 0                            # goes up with every lock()
        self._waiting = []                          # finished works the disk had no room for yet: (record, sources, stored)
        self._renewal = None                        # dict(state=, done=, of=)
        self._state = self._read_state()

    # --- the switch and the wrong passwords

    def _read_state(self):
        try:
            value = json.loads(shared_file.read_text(io_path(self.root / STATE)))
            return dict(on=value['on'] is True, wrong=max(0, int(value['wrong'])), at=float(value['at']), moved=str(value.get('moved') or '')[:32])
        except FileNotFoundError:
            return dict(on=False, wrong=0, at=0., moved='')
        except (OSError, ValueError, KeyError, TypeError):
            # Not to be told from one that was on: the films made next are sealed rather than not.
            return dict(on=self.vault.exists(), wrong=FREE_TRIES, at=self.clock(), moved=secrets.token_hex(8) if self.vault.exists() else '')

    def _keep_state(self, **changes):
        self._state, before = dict(self._state, **changes), self._state
        try:
            vaults._folder(io_path(self.root))
            vaults._write_private(self.root / STATE, json.dumps(self._state).encode())
        except OSError:
            if 'on' in changes:
                self._state = before
                raise
            # A full disk is no reason to keep the folder shut: wrong passwords are then counted here only.

    @property
    def on(self):
        return self._state['on']

    def moved(self, mark=None):
        """A mark that is another after works were moved in: a browser that has not seen it may still keep pictures of them from before.
        Kept in the folder, for the page or the service may end in the middle of several."""
        with self._lock:
            if mark is not None and mark != self._state['moved']:
                self._keep_state(moved=mark)
            return self._state['moved']

    def switch(self, on):
        with self._lock:
            if on and not self.vault.exists():
                raise Refused('not_made')
            if on != self._state['on']:
                self._keep_state(on=bool(on))
        self.changed()

    def wait_seconds(self):
        """Until another password is looked at. A clock put back does not shorten it, one put forward cannot be told."""
        wrong = self._state['wrong']
        if wrong < FREE_TRIES:
            return 0
        whole = min(LONGEST_WAIT, 5 * 2 ** min(10, wrong - FREE_TRIES))
        passed = self.clock() - self._state['at']
        return math.ceil(whole - passed) if 0 <= passed < whole else 0 if passed >= whole else whole

    def _try(self, act):
        """`act` with a password of the person's: counted as wrong before it is looked at, taken back when it was right."""
        if not self._password_turn.acquire(blocking=False):
            raise Refused('busy', 1)
        try:
            with self._lock:
                if wait := self.wait_seconds():
                    raise Refused('wait', wait)
                before = self._state['wrong']
                self._keep_state(wrong=before + 1, at=self.clock())
            after = before          # stopped by something else: neither right nor wrong
            try:
                act()
                after = 0
            except vaults.WrongPassword:
                after = before + 1
                raise Refused('wrong', self.wait_seconds()) from None
            except vaults.KeysChanged:
                after = before + 1  # not to be told from a wrong one
                raise Refused('keys_changed', self.wait_seconds()) from None
            finally:
                with self._lock:
                    if after != self._state['wrong']:
                        self._keep_state(wrong=after)
        finally:
            self._password_turn.release()

    # --- made, locked, unlocked

    def made(self):
        return self.vault.exists()

    def locked(self):
        return self._works is None

    def status(self):
        with self._lock:
            value = dict(made=self.made(), locked=self.locked(), on=self.on, wait_s=self.wait_seconds(), min_length=vaults.MIN_LENGTH,
                         waiting=len(self._waiting), keys='ok')
            if self._works is not None:
                value['count'] = sum(1 for _, work in self._works.values() if not work.get('deleted_at'))
                if self._damaged:
                    value['damaged'] = self._damaged
                if self._unread:
                    value['unread'] = len(self._unread)
            if value['made']:
                try:
                    value['keys'] = 'unfinished' if self.vault.unfinished() else 'ok'
                except vaults.KeysChanged:
                    value['keys'] = 'changed'
                except (OSError, vaults.Damaged):
                    value['keys'] = 'damaged'
            elif self.vault.lost():
                value['keys'] = 'lost'      # works are here and no key: nothing is made anew over them
            return value

    def ready(self):
        """Asked before a private film is begun, so that it is not lost when it is done: whether it could be put in now, the
        folder locked or not. Not when the record of the keys changed and only the password tells which one is ours."""
        try:
            self.vault.unfinished()
        except vaults.KeysChanged:
            raise Refused('unlock_first') from None
        except (OSError, vaults.Damaged):
            raise Refused('keys_damaged') from None

    def make(self, password):
        _acceptable(password)
        if not self._password_turn.acquire(blocking=False):
            raise Refused('busy', 1)
        try:
            if self.vault.exists() or self.vault.lost():
                raise Refused('made')
            self.vault.make(password)
            self._load_or_lock()
        finally:
            self._password_turn.release()
        self.changed()

    def unlock(self, password):
        self._try(lambda: self.vault.unlock(password))
        self._load_or_lock()
        self.changed()
        try:
            if self.vault.unfinished():
                self._renew_on(password)
        except Exception as error:      # everything opens all the same; the next unlocking tries again
            logging.warning('[FreeVideo] New keys for the private folder: %s', type(error).__name__)

    def opened(self):
        """A number that is another one after every lock()."""
        return self._opened

    def lock(self):
        with self._lock:
            self._opened += 1
            self.vault.lock()
            self._works, self._damaged, self._unread = None, 0, set()
        self.changed()

    def _load_or_lock(self):
        try:
            self._load()
        except BaseException:       # it is said to be locked, so the key goes too: nothing would lock it later
            self.lock()
            raise

    def _load(self):
        with self._load_turn:
            with self._lock:
                if self._works is not None:
                    return
                turn, self._coming = self._opened, {}
            works, older, damaged, unread = {}, [], 0, set()
            for path in list(self.vault._works()):
                try:
                    if io_path(path).stat().st_size != RECORD_FILE:
                        continue
                    record = self._parse(self._read(path.name))
                except FileNotFoundError:
                    continue
                except vaults.Damaged:
                    damaged += 1
                    continue
                except OSError as error:            # held by another program, or not ours to read: the others open all the same
                    logging.warning('[FreeVideo] A file of the private folder could not be read yet: %s', type(error).__name__)
                    unread.add(path.name)
                    continue
                if record is not None:
                    self._sort_in(works, path.name, record, older)
            with self._lock:
                if turn != self._opened or self.vault.locked():
                    raise vaults.Locked
                self._works, self._damaged, self._coming, self._unread = {**works, **self._coming}, damaged, None, unread
        if unread:
            threading.Thread(target=self._read_later, args=(turn,), name='private-unread', daemon=True).start()
        with contextlib.suppress(OSError):          # another program has one of them open: the next time
            for name in older:
                self.vault.remove(name)
            for record in self.works(deleted=True, limit=10 ** 6)[0]:
                if self.clock() - record['deleted_at'] > DELETED_SECONDS:
                    self.purge(record['id'])
        with contextlib.suppress(OSError, vaults.Locked):
            self._drop_orphans()

    @staticmethod
    def _sort_in(works, name, record, older):
        """Stopped between putting a newer record there and removing the older, both are there: the newer counts."""
        row, known = (name, record), works.get(record['id'])
        if known is not None:
            row, known = sorted((known, row), key=lambda each: -each[1]['revision'])
            older.append(known[0])
        works[record['id']] = row

    def _read_later(self, turn):
        """What could not be read when the folder was unlocked, every few seconds until it can be or the folder is locked."""
        while True:
            time.sleep(AGAIN_SECONDS)
            with self._lock:
                if turn != self._opened or not self._unread:
                    return
                names = list(self._unread)
            for name in names:
                record, damaged, older = None, 0, []
                try:
                    record = self._parse(self._read(name))
                except FileNotFoundError:
                    pass
                except vaults.Damaged:
                    damaged = 1
                except vaults.Locked:
                    return
                except OSError:
                    continue
                with self._lock:
                    if turn != self._opened:
                        return
                    self._unread.discard(name)
                    self._damaged += damaged
                    if record is not None and record['id'] in self._dropped:
                        older.append(name)
                    elif record is not None:
                        self._sort_in(self._works, name, record, older)
                    for each in older:
                        with contextlib.suppress(OSError):
                            self.vault.remove(each)
                self.changed()

    def _drop_orphans(self):
        """Whole films without a record: the power went before it was written, and nobody could ever see them. Only when every
        record was read, so that none may name them, and only when it was already so two days ago: a folder that is being put
        back from a backup gets its films and their records one by one, with whatever times that program gives them."""
        with self._lock:
            if self._works is None or self._damaged or self._unread or self._putting or self._waiting:
                return
            seen, now, unnamed = self._first_seen(), self.clock(), {}
            known = {name for name, _ in self._works.values()}
            known |= {each['at'] for _, record in self._works.values() for each in record['files'].values()}
            old, sure = [], True
            for path in self.vault._works():
                if path.name in known:
                    continue
                since = seen.get(path.name, now)
                unnamed[path.name] = since if since <= now else now
                young = now - unnamed[path.name] < ORPHAN_SECONDS
                if io_path(path).stat().st_size <= RECORD_FILE:        # a record cut short has another size: then nothing is sure
                    try:
                        self._read(path.name)
                    except vaults.Damaged:
                        self._damaged += not young      # one seen just now may still be on its way here
                        sure = False
                    except OSError:
                        sure = False
                if not young:
                    old.append(path.name)
            old = old if sure else []       # when each was first seen is noted all the same
            for name in old:
                self.vault.remove(name)
                del unnamed[name]
            if unnamed != seen:
                with contextlib.suppress(OSError):      # not noted: seen for the first time the next time
                    vaults._write_private(self.root / UNNAMED, json.dumps(unnamed).encode())
        if old:
            logging.info('[FreeVideo] %d files of private works that were cut off were removed', len(old))

    def _first_seen(self):
        try:
            value = json.loads(io_path(self.root / UNNAMED).read_bytes())
        except (OSError, ValueError):
            return {}
        return {name: at for name, at in value.items() if _number(at)} if isinstance(value, dict) else {}

    def _read(self, name):
        with self.vault.open(name) as stream:
            return stream.read()

    def _later(self, paths):
        """How many of these are records a later version made. One that cannot be read now may be one: nothing goes until it can."""
        count = unread = 0
        for path in paths:
            try:
                if io_path(path).stat().st_size == RECORD_FILE:
                    self._parse(self._read(path.name))
            except Newer:
                count += 1
            except OSError:
                unread += 1
            except vaults.Damaged:
                pass
        if unread:
            raise Refused('unread_files', AGAIN_SECONDS, count=unread)
        return count

    @staticmethod
    def _parse(data):
        """The record in a small sealed file; None for any other, such as a small picture. Damaged: a record we cannot read, such
        as a later version's; it is counted, never taken for something nobody needs."""
        if not data.startswith(b'{"private_work":'):
            return None
        try:
            value = json.loads(data)
            if type(value['private_work']) is int and value['private_work'] > 1:
                raise Newer
            files, deleted = value['files'], value['deleted_at']
            if (value['private_work'] == 1 and type(value['revision']) is int and value['kind'] in KINDS and IDENTITY.fullmatch(value['id'])
                    and isinstance(value['name'], str) and isinstance(value['prompt'], str) and _number(value['made_at'])
                    and (deleted is None or _number(deleted)) and type(value['favourite']) is bool
                    and all(value[key] is None or _number(value[key]) for key in ('width', 'height', 'seconds'))
                    and all(IDENTITY.fullmatch(each['at']) and isinstance(each['type'], str) and type(each['bytes']) is int
                            for each in files.values())):
                return value
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
        raise vaults.Damaged

    # --- the works

    def _need(self, identity):
        with self._lock:
            if self._works is None:
                raise vaults.Locked
            row = self._works.get(identity)
            if row is None:
                raise Refused('gone')
            return row

    def shown(self, record):
        value = {key: record.get(key) for key in SHOWN}
        if record.get('deleted_at'):
            value['purge_at'] = record['deleted_at'] + DELETED_SECONDS
        return value

    def works(self, deleted=False, after=None, limit=60):
        """(records, the id to go on after or None), the newest first."""
        with self._lock:
            if self._works is None:
                raise vaults.Locked
            rows = [record for _, record in self._works.values() if bool(record.get('deleted_at')) == deleted]
        rows.sort(key=lambda record: (-(record.get('deleted_at') or record['made_at']), record['id']))
        start = next((n + 1 for n, record in enumerate(rows) if record['id'] == after), 0) if after else 0
        page = rows[start:start + limit]
        return page, page[-1]['id'] if start + limit < len(rows) else None

    def change(self, identity, *, name=None, favourite=None, deleted=None):
        with self._lock:
            old, record = self._need(identity)
            changes = {}
            if name is not None:
                changes['name'] = _words(' '.join(str(name).split()), NAME)
            if favourite is not None:
                changes['favourite'] = bool(favourite)
            if deleted is not None:
                changes['deleted_at'] = (record.get('deleted_at') or self.clock()) if deleted else None
            if any(record.get(key) != value for key, value in changes.items()):
                record = dict(record, **changes, revision=record['revision'] + 1)
                self._works[identity] = self._put_record(record), record
                self.vault.remove(old)
            return record

    def purge(self, identity):
        """For good, only what was deleted before. The record goes last: stopped half way, the work is still there to be purged,
        and no file stays behind that nobody names."""
        with self._lock:
            name, record = self._need(identity)
            if not record.get('deleted_at'):
                raise Refused('not_deleted')
            self._drop(identity)

    def _drop(self, identity):
        with self._lock:
            name, record = self._need(identity)
            for each in record['files'].values():
                self.vault.remove(each['at'])
            self.vault.remove(name)
            del self._works[identity]
            self._dropped.add(identity)

    def moved_out(self, identity, act):
        """`act(record)` writes the work down as an ordinary one and checks it; only then is it removed here."""
        with self._lock:
            _, record = self._need(identity)
            if identity in self._leaving or self.renewal()['state'] in ('running', 'waiting'):
                raise Refused('busy', 1)
            self._leaving.add(identity)
        try:
            result = act(record)
            self._drop(identity)
        finally:
            with self._lock:
                self._leaving.discard(identity)
        return result

    def _put_record(self, record):
        data = json.dumps(dict(private_work=1, **{k: v for k, v in record.items() if k != 'private_work'}), ensure_ascii=False,
                          separators=(',', ':')).encode()
        if len(data) > vaults.ROOM:
            raise ValueError('a record is one piece')
        with self._create() as out:
            out.write(data)
        return out.name

    def _create(self):
        try:
            return self.vault.create()
        except vaults.KeysChanged:      # changed while the program runs: sealed as before, seen again once it is put right
            return self.vault.create(known=True)

    def add(self, kind, prompt, sources, *, name='', width=None, height=None, seconds=None, made_at=None, stored=lambda: None):
        """Put a finished work in, the folder locked or not; no password is needed. `sources`: {role: (opener, type)}; each opener
        gives a stream, more than once if need be. Its id, or None when the disk took nothing: then it is tried again until
        there is room (`status()['waiting']`). `stored()` once the sources are not needed any more."""
        record = self._record(kind, prompt, sources, name, width, height, seconds, made_at)
        try:
            identity = self._put(record, sources)
        except Exception:
            logging.warning('[FreeVideo] A private work could not be put in yet')     # a full disk
            with self._lock:
                self._waiting.append((record, sources, stored))
                alone = len(self._waiting) == 1
            if alone:
                threading.Thread(target=self._put_waiting, name='private-waiting', daemon=True).start()
            self.changed()
            return None
        stored()
        return identity

    def move_in(self, kind, prompt, sources, then, *, favourite=False, was=None, **about):
        """Put an ordinary work in: written, read back from the disk and compared, and only then `then()`, which removes the
        ordinary one. When that raises, the ordinary one is still there and this one is taken back. The folder may be locked."""
        record = dict(self._record(kind, prompt, sources, **about), favourite=bool(favourite), was=was)
        return self._put(record, sources, then)

    def _record(self, kind, prompt, sources, name='', width=None, height=None, seconds=None, made_at=None):
        if kind not in KINDS or not sources or any(shown not in TYPES and not role.startswith(FILE) for role, (_, shown) in sources.items()):
            raise ValueError('kind or type')
        prompt = _words(prompt, PROMPT)
        while len(json.dumps(prompt, ensure_ascii=False).encode()) > vaults.ROOM // 2:
            prompt = prompt[:len(prompt) * 3 // 4]          # the whole of it goes along as a file of the work
        return dict(id=secrets.token_hex(16), revision=1, kind=kind, name=_words(' '.join(name.split()), NAME), prompt=prompt, width=width, height=height,
                    seconds=seconds, made_at=self.clock() if made_at is None else made_at, favourite=False, deleted_at=None)

    def _put(self, record, sources, then=None):
        files, put = {}, []
        with self._lock:
            self._putting += 1
        try:
            for role, (opener, shown) in sources.items():
                with opener() as incoming, self._create() as out:
                    out.checked = then is not None
                    while data := incoming.read(1 << 20):
                        out.write(data)
                put.append(out.name)
                files[role] = dict(at=out.name, type=shown, bytes=out.size)
            record = dict(record, files=files)
            with self._lock:
                name = self._put_record(record)     # last: before it nobody knows of the files
                put.append(name)
                known = self._coming if self._works is None else self._works
                if known is not None:
                    known[record['id']] = name, record
            if then is not None:
                if not self.locked():       # the keys open it as well, not only its own
                    with contextlib.suppress(vaults.Locked):
                        for each in files.values():
                            with self.vault.open(each['at']) as stream:
                                stream.read(1)
                then()
        except BaseException:
            with self._lock:
                for known in (self._coming, self._works):
                    if known is not None:
                        known.pop(record['id'], None)
                for each in reversed(put):      # the record first: none names files that are gone
                    self.vault.remove(each)
            raise
        finally:
            with self._lock:
                self._putting -= 1
        return record['id']

    def _put_waiting(self):
        while True:
            time.sleep(AGAIN_SECONDS)
            with self._lock:
                record, sources, stored = self._waiting[0]
            try:
                self._put(record, sources)
            except Exception:
                continue
            with self._lock:
                del self._waiting[0]
                done = not self._waiting
            stored()
            self.changed()
            if done:
                return

    def open(self, identity, role):
        """(stream, type, bytes)."""
        _, record = self._need(identity)
        each = record['files'].get(role)
        if each is None or each['type'] not in TYPES or role.startswith(FILE):
            raise Refused('gone')
        return self.vault.open(each['at']), each['type'], each['bytes']

    # --- the password

    def new_password(self, old, new, renew=False):
        """`renew`: the former one may be known to others, so everything is written again under new keys, in the background."""
        _acceptable(new)
        if self.locked():
            raise vaults.Locked
        if self._renewal and self._renewal['state'] in ('running', 'waiting'):
            raise Refused('busy', 1)
        if not renew:
            self._try(lambda: self.vault.change_password(old, new))
        else:
            self._try(lambda: self._renew_on(new, old))

    def renewal(self):
        return dict(self._renewal) if self._renewal else dict(state='none', done=0, of=0)

    def _renew_on(self, password, old=None):
        """Without `old` what was begun before goes on. Returns once the password was found right and the new keys are in use;
        the files follow in the background."""
        said, begun, wrong = dict(state='running', done=0, of=0), threading.Event(), []
        threading.Thread(target=self._renew, args=(password if old is None else old, password, said, self._opened, begun, wrong),
                         name='private-renewal', daemon=True).start()
        begun.wait()
        if wrong:
            raise wrong[0]
        self._renewal = said

    def _renew(self, old, password, said, turn, begun, wrong):
        """Until every file is under the new keys: a file put in meanwhile, or held by another program, takes another round."""
        def progress(done, total):
            said.update(done=done, of=total)
            begun.set()
        try:
            while True:
                said['state'] = 'running'
                with contextlib.suppress(vaults.Busy):
                    broken = self.vault.renew(old, password, progress)
                    old = password
                    if not self.vault.unfinished():
                        said['state'] = 'done'
                        if broken:
                            said['damaged'] = len(broken)
                        return
                said['state'] = 'waiting'
                end = time.monotonic() + AGAIN_SECONDS
                while time.monotonic() < end:
                    if turn != self._opened:
                        raise vaults.Locked
                    time.sleep(.2)
        except vaults.Locked as error:
            said['state'] = 'stopped'       # goes on with the next unlocking
            if not begun.is_set():
                wrong.append(error)
        except Exception as error:
            said['state'] = 'failed'
            if not begun.is_set():
                wrong.append(error)
            else:
                logging.warning('[FreeVideo] New keys for the private folder: %s', type(error).__name__)
        finally:
            begun.set()
            self.changed()

    def remove(self, password=None, lose=None):
        """Give the private folder up: only when nothing is in it any more, the deleted included. Files that cannot be opened
        (cut short) keep it as well, until the person says with the password that these `lose` files go too."""
        if lose is not None:
            self._try(lambda: self.vault.right(password))
        with self._lock:
            if self._works is None:
                raise vaults.Locked
            if self._putting or self.renewal()['state'] in ('running', 'waiting'):
                raise Refused('busy', 1)
            if self._works or self._waiting:
                raise Refused('not_empty')
            if self._unread:                        # held by another program: whose they are is not known yet
                raise Refused('unread_files', AGAIN_SECONDS, count=len(self._unread))
            seen, now = self._first_seen(), self.clock()
            left = list(self.vault._works())        # cut off while being put in, or a backup half put back: without the keys nobody opens them
            if self._damaged:
                if later := self._later(left):      # whole works: never named as files nobody can open
                    raise Refused('newer_files', count=later)
                if lose != len(left):               # as many as were named to the person, no more
                    raise Refused('broken_files', count=len(left))
            elif left and (newest := max(min(seen.get(path.name, now), now) for path in left)) > now - ORPHAN_SECONDS:
                raise Refused('leftovers', math.ceil(newest + ORPHAN_SECONDS - now), count=len(left))
            self._keep_state(on=False)
            try:
                for path in left:
                    io_path(path).unlink(missing_ok=True)
                for name in (vaults.KEYS, vaults.KEYS_COPY, UNNAMED):
                    io_path(self.root / name).unlink(missing_ok=True)
            except OSError as error:
                stopped = error
            else:
                stopped = None
                self.vault = vaults.Vault(self.root)
                self._opened += 1
                self._works = None
        self.changed()      # stopped halfway as well: films are not made privately any more
        if stopped is not None:
            raise stopped
