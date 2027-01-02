"""Private works on disk: every file sealed, under a name that says nothing, readable only with the person's password.

One pair of keys belongs to the private folder. The open half is on disk as it is, so a film can be put in while the
folder is locked; the other half is on disk only sealed by a key made from the password (scrypt). Each file has a key of
its own, sealed to the open half (HPKE, RFC 9180) at the head of the file. Its content follows in pieces of 64 KiB, each
AES-256-GCM with the piece's number and whether it is the last in the nonce: a piece that is changed, moved, left out or
taken from another file does not open, nor does a file cut short. The last piece is filled up, so a file tells its
length only to 64 KiB. All of it is the `cryptography` package; nothing here is a cipher of our own.

What is only needed while a film is made is sealed the same way with a key that is never written down (`Passing`):
after a crash nobody can read it, and the next start removes it.

Neither the password nor an opened key is written to disk, put in a log line or in an error. What this cannot do: hide how
many files there are, about how large they are and when the folder changed; clear what the system wrote to its swap file
from this process's memory; clear what a disk still holds of a file that was there unsealed before.
"""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import threading
import unicodedata
import weakref

from .agent import private_file
from .long_paths import io_path
from . import shared_file

PIECE = 64 * 1024               # bytes on disk of one piece's content, the filled last one included
ROOM = PIECE - 4                # ...of which this much is the file's; the last 4 say how much is used
TAG = 16
MAGIC = b'FVPRIV1\n'
SEALED_KEY = 32 + 32 + TAG      # the HPKE share, then the file's key sealed
HEAD = len(MAGIC) + 1 + 16 + SEALED_KEY
TO_FOLDER, PASSING = b'\1', b'\2'
KDF = dict(n=2 ** 17, r=8, p=1)  # 128 MiB, about half a second
MIN_LENGTH = 10
RECORD_BYTES = 64 * 1024
KEYS, KEYS_COPY, WORKS, RUN = 'keys.json', 'keys-copy.json', 'works', 'run'
HALF_WRITTEN = re.compile(r'\.[0-9a-f]{16}')


class Locked(Exception):
    """The folder is locked: what was asked for needs the password."""


class WrongPassword(Exception):
    pass


class Damaged(Exception):
    """A sealed file that was changed, cut short, or does not belong to this folder."""


class KeysChanged(Exception):
    """The record of the keys says something else than before: what was put in since may be sealed to a stranger. The person
    is told; nothing is put right behind their back (unlock(put_back=True) once they said so)."""


class Busy(Exception):
    """The keys are being changed already."""


class KeysLost(Exception):
    """Works are here but no record of their keys: a new password would shut them for good. A backup may have the record."""


def _password(text):
    """The bytes of a password, the same from every keyboard and system: RFC 8265 (OpaqueString), so an accent typed as one
    character or as two is one, and any space is a space."""
    if not isinstance(text, str):
        raise ValueError('password')
    text = unicodedata.normalize('NFC', ''.join(' ' if unicodedata.category(c) == 'Zs' else c for c in text))
    if any(unicodedata.category(c) in ('Cc', 'Cs') for c in text):
        raise ValueError('password')
    return text


def _settled(folder):
    """The names in `folder` are on the disk too, not only the files (Windows writes them with the rename)."""
    if os.name == 'nt':
        return
    descriptor = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    except OSError:
        pass            # a file system that cannot
    finally:
        os.close(descriptor)


def available():
    """Whether this Python can seal at all."""
    try:
        from cryptography.hazmat.primitives import hpke  # noqa: F401
        return True
    except Exception:
        return False


def _suite():
    from cryptography.hazmat.primitives import hpke
    return hpke.Suite(hpke.KEM.X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.AES_256_GCM)


def _aead(key):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    return AESGCM(key)


def _nonce(number, last):
    return number.to_bytes(11, 'big') + (b'\1' if last else b'\0')


def _folder(path):
    """`path` and the folders above it that are missing, open to this account only."""
    missing = []
    while not path.exists():
        missing.append(path)
        path = path.parent
    for each in reversed(missing):
        each.mkdir(mode=0o700, exist_ok=True)
        _settled(each.parent)       # a film's original goes once the film is in here


def _write_private(target, data):
    """`data` at `target`, whole or not at all, still there after a power loss, for this account only."""
    target = io_path(target)
    temporary = target.with_name('.' + secrets.token_hex(8))
    descriptor = private_file.create(temporary)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        shared_file.replace(temporary, target)
        _settled(target.parent)
    finally:
        temporary.unlink(missing_ok=True)


class Writer(io.RawIOBase):
    """A sealed file being written. It has its name only once close() has sealed the last piece; abort() leaves nothing."""

    def __init__(self, target, kind, seal_key, name=b'', turn=None, aside=None):
        """`name` is bound into every piece: a sealed file under another one's name does not open. `turn` is a lock held
        while the file takes its name. `aside`: the folder it is written in until then, on the same disk."""
        super().__init__()
        self._taking = turn or contextlib.nullcontext()
        self.target = io_path(target)
        _folder(self.target.parent)
        head = MAGIC + kind + secrets.token_bytes(16)
        key = secrets.token_bytes(32)
        self._aead, self._head, self._held, self._number = _aead(key), head + name, bytearray(), 0
        self._lasting = kind == TO_FOLDER       # what is only passed on is worth nothing after a power loss
        self.size, self.checked, self._sum = 0, False, hashlib.sha256()
        self._temporary = (self.target.parent if aside is None else io_path(aside)) / ('.' + secrets.token_hex(8))
        self._stream = os.fdopen(private_file.create(self._temporary), 'wb')
        try:
            self._stream.write(head + seal_key(key, self._head))
        except BaseException:
            self.abort()
            raise

    def writable(self):
        return True

    def write(self, data):
        if self._stream is None:
            raise ValueError('closed')
        data = memoryview(data).cast('B')
        self.size += len(data)
        if self.checked:
            self._sum.update(data)
        at = 0
        if self._held:
            at = min(ROOM - len(self._held), len(data))
            self._held += data[:at]
        # A full piece waits until more comes: the last one is sealed as the last.
        if len(self._held) == ROOM and at < len(data):
            self._seal(self._held, False)
            self._held.clear()
        if not self._held:
            while len(data) - at > ROOM:
                self._seal(data[at:at + ROOM], False)
                at += ROOM
            self._held += data[at:]
        return len(data)

    def _seal(self, data, last):
        body = b''.join((data, bytes(ROOM - len(data)), len(data).to_bytes(4, 'big')))
        self._stream.write(self._aead.encrypt(_nonce(self._number, last), body, self._head))
        self._number += 1

    def close(self):
        if self._stream is None:
            return super().close()
        try:
            self._seal(self._held, True)
            self._stream.flush()
            if self._lasting:
                os.fsync(self._stream.fileno())
            self._stream.close()
            if self.checked:
                self._read_back()
            with self._taking:
                shared_file.replace(self._temporary, self.target)
            if self._lasting:
                _settled(self.target.parent)
        except BaseException:
            self.abort()
            raise
        self._stream, self._aead = None, None
        self._held.clear()
        super().close()

    def _read_back(self):
        """Damaged unless what is on the disk opens to what was written. With the file's own key, so the folder may be locked."""
        from cryptography.exceptions import InvalidTag
        again, left = hashlib.sha256(), self._number
        with open(self._temporary, 'rb') as stream:
            if hasattr(os, 'posix_fadvise'):        # from the disk, not from memory
                os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
            stream.seek(HEAD)
            for number in range(self._number):
                left -= 1
                try:
                    body = self._aead.decrypt(_nonce(number, not left), stream.read(PIECE + TAG), self._head)
                except InvalidTag:
                    raise Damaged from None
                again.update(body[:int.from_bytes(body[ROOM:], 'big')])
            if stream.read(1) or again.digest() != self._sum.digest():
                raise Damaged

    def abort(self):
        stream, self._stream, self._aead = self._stream, None, None
        self._held.clear()
        if stream is not None:
            stream.close()
            self._temporary.unlink(missing_ok=True)
        super().close()

    def __exit__(self, kind, value, trace):
        self.abort() if kind else self.close()

    def __del__(self):
        # Never finish a file nobody closed.
        try:
            self.abort()
        except Exception:
            pass


class Reader(io.RawIOBase):
    """A sealed file opened for reading from any place: what a video player's jumps and PyAV need."""

    def __init__(self, path, open_key, name=b''):
        super().__init__()
        self._at, self._kept = 0, (None, b'')
        self._stream = open(io_path(path), 'rb')
        try:
            head = self._stream.read(HEAD)
            size = os.fstat(self._stream.fileno()).st_size - HEAD
            if len(head) != HEAD or not head.startswith(MAGIC) or size <= 0 or size % (PIECE + TAG):
                raise Damaged
            plain = head[:len(MAGIC) + 17]
            self._head = plain + name
            self._aead = _aead(open_key(plain[len(MAGIC):len(MAGIC) + 1], head[len(plain):], self._head))
            self._pieces = size // (PIECE + TAG)
            # The last piece is opened first: it says how long the file is, and that nothing is missing behind.
            self.size = (self._pieces - 1) * ROOM + len(self._piece(self._pieces - 1))
        except BaseException:
            self._stream.close()
            raise

    def _piece(self, number):
        if self._kept[0] == number:
            return self._kept[1]
        from cryptography.exceptions import InvalidTag
        aead = self._aead
        if aead is None:
            raise Locked
        self._stream.seek(HEAD + number * (PIECE + TAG))
        try:
            body = aead.decrypt(_nonce(number, number == self._pieces - 1), self._stream.read(PIECE + TAG), self._head)
        except (InvalidTag, ValueError):
            raise Damaged from None
        used = int.from_bytes(body[ROOM:], 'big')
        if used > ROOM or used < ROOM and number != self._pieces - 1:
            raise Damaged
        self._kept = number, body[:used]
        return self._kept[1]

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self._at

    def seek(self, offset, whence=os.SEEK_SET):
        at = offset + (0 if whence == os.SEEK_SET else self._at if whence == os.SEEK_CUR else self.size)
        if at < 0:
            raise ValueError('negative place')
        self._at = at
        return at

    def readinto(self, buffer):
        if self._at >= self.size or not len(buffer):
            return 0
        number, start = divmod(self._at, ROOM)
        data = self._piece(number)[start:start + len(buffer)]
        buffer[:len(data)] = data
        self._at += len(data)
        return len(data)

    def close(self):
        if not self.closed:
            self._stream.close()
            self._aead, self._kept = None, (None, b'')
        super().close()


class Passing:
    """What is sealed only while a film is made. The key is in this process's memory alone; a process that needs one of the
    files gets the key through the pipe it is asked by, never by a file, a command line or an environment variable."""

    def __init__(self, root, key=None, aside=None):
        self.root, self.key, self.aside = Path(root), key or secrets.token_bytes(32), aside

    def path(self):
        return self.root / RUN / secrets.token_hex(16)

    def create(self, target=None):
        return Writer(target or self.path(), PASSING, lambda key, head: self._wrap(key, head), aside=self.aside)

    def _wrap(self, key, head):
        nonce = secrets.token_bytes(12)
        return (nonce + _aead(self.key).encrypt(nonce, key, head)).ljust(SEALED_KEY, b'\0')

    def open(self, path):
        def key(kind, sealed, head):
            from cryptography.exceptions import InvalidTag
            if kind != PASSING:
                raise Damaged
            try:
                return _aead(self.key).decrypt(sealed[:12], sealed[12:12 + 32 + TAG], head)
            except InvalidTag:
                raise Damaged from None
        return Reader(path, key)


class Vault:
    """The private folder at `root`. One process has it open, the page service: a process that makes a film hands over what it
    made (Passing) and never holds a key of the folder.

    The record of the keys, twice on disk: the open half, the closed one sealed by the password, and the closed halves used
    before (renew) for as long as a file may still need one, sealed by the present password too. Which open half is ours is
    known from the password alone. While the folder is locked, a record cannot prove itself: any other open half than the one
    this process knows, or two records that differ in it, and nothing is taken in until the person has unlocked."""

    def __init__(self, root):
        self.root = Path(root)
        self._lock = threading.RLock()          # never held while a password is worked on or a file is read or written
        self._changing = threading.Lock()       # one change of the keys at a time
        self._private, self._before = None, []  # `_before`: the closed halves used before, the latest first
        self._half, self._number = None, 0      # the open half and the record's number known here; the number only goes up
        self._turn = 0                          # goes up with every lock(): what was under way then comes too late
        self._readers = weakref.WeakSet()

    # --- the keys

    def exists(self):
        """Whether a password was ever set. A record that cannot be read counts as there: never made anew over it."""
        return any(os.path.lexists(io_path(self.root / name)) for name in (KEYS, KEYS_COPY))

    def lost(self):
        """Works are here and no record of their keys."""
        return not self.exists() and any(True for _ in self._works())

    def _works(self):
        folder = io_path(self.root / WORKS)
        return (path for path in folder.glob('??/*') if re.fullmatch('[0-9a-f]{32}', path.name)) if folder.is_dir() else ()

    def locked(self):
        return self._private is None

    def _records(self):
        """What the key files say, the newest first. Without one of them everything here is lost, so there are two."""
        found, problem = [], None
        for name in (KEYS, KEYS_COPY):
            try:
                value = self._read_keys(name)
                if value not in found:
                    found.append(value)
            except (OSError, ValueError, KeyError, TypeError, AttributeError, Damaged) as error:
                problem = problem or error
        if not found:
            raise Damaged from problem
        found.sort(key=lambda value: -value['number'])
        return found

    def _record(self):
        """The record that counts, as far as it can be told without the password."""
        with self._lock:
            found = self._records()
            if len({value['open'] for value in found}) > 1 or self._half and (
                    found[0]['open'] != self._half or found[0]['number'] < self._number):
                raise KeysChanged
            self._half, self._number = found[0]['open'], found[0]['number']
            return found[0]

    def _read_keys(self, name):
        value = json.loads(shared_file.read_text(io_path(self.root / name))[:RECORD_BYTES])
        if value['version'] != 1 or not all(type(value[k]) is int for k in ('n', 'r', 'p', 'number')) or not (
                2 ** 14 <= value['n'] <= 2 ** 20 and value['n'] & (value['n'] - 1) == 0 and value['r'] == 8
                and 1 <= value['p'] <= 4 and value['number'] > 0) or type(value['unfinished']) is not bool:
            raise Damaged
        if len(bytes.fromhex(value['salt'])) != 16:
            raise Damaged
        for each in (value, *value['before']):
            if len(bytes.fromhex(each['open'])) != 32 or len(bytes.fromhex(each['sealed'])) != 12 + 32 + TAG:
                raise Damaged
        if value['sum'] != self._sum(value):
            raise Damaged
        return value

    @classmethod
    def _sum(cls, value):
        """Shows a broken record while the folder is locked: a film sealed to a broken open half could never be opened."""
        return hashlib.sha256(cls._bound(value) + json.dumps([value['sealed'], *(each['sealed'] for each in value['before'])]).encode()).hexdigest()

    @staticmethod
    def _bound(value):
        """What each sealed key is tied to: another open half, salt or cost put in its place, or a former one taken out, is
        noticed."""
        return json.dumps([value[k] for k in ('version', 'number', 'n', 'r', 'p', 'salt', 'open', 'unfinished')]
                          + [each['open'] for each in value['before']]).encode()

    @staticmethod
    def _from_password(password, value):
        return hashlib.scrypt(password.encode('utf-8'), salt=bytes.fromhex(value['salt']), n=value['n'], r=value['r'],
                              p=value['p'], dklen=32, maxmem=2 * 128 * value['r'] * value['n'])

    def _make_record(self, password, number, private, before=(), unfinished=False):
        """About half a second: never under the lock."""
        password = _password(password)
        if len(password) < MIN_LENGTH:
            raise ValueError('short_password')
        half = lambda key: key.public_key().public_bytes_raw().hex()
        value = dict(version=1, number=number, **KDF, salt=secrets.token_hex(16), open=half(private), unfinished=unfinished,
                     before=[dict(open=half(key)) for key in before])
        aead = _aead(self._from_password(password, value))
        for record, key in zip((value, *value['before']), (private, *before)):
            nonce = secrets.token_bytes(12)
            record['sealed'] = (nonce + aead.encrypt(nonce, key.private_bytes_raw(), self._bound(value) + record['open'].encode())).hex()
        value['sum'] = self._sum(value)
        if len(json.dumps(value)) > RECORD_BYTES:
            raise OSError('too many former keys')
        return value

    def _keep(self, value, instead=None):
        """Both files say `value`; `instead` of what they must say until now. In this order always, and under the lock."""
        if instead is not None and self._records()[0] != instead:
            raise KeysChanged
        _folder(io_path(self.root))
        for name in (KEYS, KEYS_COPY):
            try:
                if self._read_keys(name) == value:
                    continue
            except (OSError, ValueError, KeyError, TypeError, AttributeError, Damaged):
                pass
            _write_private(self.root / name, json.dumps(value).encode())
        self._half, self._number = value['open'], value['number']

    def make(self, password):
        """Set the folder up. Without this password nothing in it can ever be read again: there is no other way in."""
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
        with self._only_change():
            if self.exists():
                raise FileExistsError('private folder')
            if self.lost():
                raise KeysLost
            private = X25519PrivateKey.generate()
            value = self._make_record(password, 1, private)
            with self._lock:
                self._keep(value)
                self._private, self._before = private, []

    @contextlib.contextmanager
    def _only_change(self):
        if not self._changing.acquire(blocking=False):
            raise Busy
        try:
            yield
        finally:
            self._changing.release()

    def _open_keys(self, password, value):
        """[the closed half, those used before it]. About half a second: never under the lock."""
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
        try:
            aead = _aead(self._from_password(_password(password), value))
        except ValueError:
            raise WrongPassword from None
        keys = []
        for record in (value, *value['before']):
            sealed = bytes.fromhex(record['sealed'])
            try:
                key = X25519PrivateKey.from_private_bytes(aead.decrypt(sealed[:12], sealed[12:], self._bound(value) + record['open'].encode()))
            except InvalidTag:
                raise (KeysChanged if keys else WrongPassword) from None
            if key.public_key().public_bytes_raw().hex() != record['open']:
                raise KeysChanged
            keys.append(key)
        return keys

    def _opened(self, password, found, put_back):
        """(record, keys) of the one this password opens. KeysChanged when another record, or what this process knows, does not
        belong to it: the password says which halves are ours, the present one and those before."""
        for value in found:
            try:
                keys = self._open_keys(password, value)
                break
            except (WrongPassword, KeysChanged):
                continue
        else:
            raise KeysChanged if self._half and all(value['open'] != self._half for value in found) else WrongPassword
        ours = {value['open'], *(each['open'] for each in value['before'])}
        if not put_back and (value is not found[0] or any(other['open'] not in ours for other in found)
                             or self._half and self._half not in ours or value['number'] < self._number):
            raise KeysChanged
        return value, keys

    def unlock(self, password, put_back=False):
        """KeysChanged: a record was put there by somebody else, or an old one put back. With `put_back`, after the person was
        told, the record this password opens is taken and the other replaced."""
        turn = self._turn
        while True:
            with self._lock:
                found = self._records()
            try:
                value, keys = self._opened(password, found, put_back)
            except (WrongPassword, KeysChanged):
                with self._lock:
                    if self._records() == found:
                        raise
                continue
            with self._lock:
                if turn != self._turn:
                    raise Locked        # locked while the password was worked on: that counts
                if self._records() != found:
                    continue            # the keys were changed meanwhile: what was just opened is no longer the record
                self._private, *self._before = keys
                self._half, self._number = value['open'], value['number']
                try:
                    self._keep(value)
                except OSError:         # a full disk is no reason to keep the folder shut
                    pass
                return

    def unfinished(self):
        """Whether renew() was stopped half way; then renew(password, password) goes on."""
        return self._record()['unfinished']

    def right(self, password):
        """The password looked at and nothing opened by it: one that is locked stays so. Raises as unlock() does."""
        with self._lock:
            found = self._records()
        self._opened(password, found, False)

    def lock(self):
        """Also ends what is being read, a film playing or an answer half sent, and new keys being made (renew)."""
        with self._lock:
            self._private, self._before = None, []
            self._turn += 1
            readers, self._readers = list(self._readers), weakref.WeakSet()
        for reader in readers:
            reader.close()

    def change_password(self, old, new):
        """Only the keys' own seal changes; no file is written again. Who has a copy of the former record and the former
        password can still open what was copied and what is added later: see renew."""
        with self._only_change():
            value = self._record()
            private, *before = self._open_keys(old, value)
            after = self._make_record(new, value['number'] + 1, private, before, value['unfinished'])
            with self._lock:
                self._keep(after, instead=value)

    def renew(self, old, new, progress=lambda done, total: None):
        """The password may be known to others: new keys, and every file written again under them, one at a time, each opened
        and compared before it takes the former one's place. Everything can be read and added meanwhile. lock() stops it at
        once (Locked); stopped by anything, both keys stay in the record, everything opens as before, and
        renew(new, new) goes on. The former keys go once no file can need them. Returns the files that would not open: for
        them the former keys stay, and another renew makes new ones all the same."""
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
        with self._only_change():
            turn, value = self._turn, self._record()
            private, *before = self._open_keys(old, value)
            if not (value['unfinished'] and old == new):
                private, before = X25519PrivateKey.generate(), [private, *before]
            value = self._replaced(value, self._make_record(new, value['number'] + 1, private, before, True), turn, private, before)
            done, broken, held = set(), set(), False
            while names := sorted({path.name for path in self._works()} - done):
                for name in names:
                    progress(len(done), len(done) + len(names))
                    names = names[1:]
                    try:
                        self._again(name, private, before, turn)
                    except Damaged:
                        broken.add(name)
                    except FileNotFoundError:
                        pass
                    except PermissionError:         # Windows, somebody watches it
                        held = True
                    done.add(name)
            finished = self._make_record(new, value['number'] + 1, private, before if broken else [], False)
            with self._lock:
                self._still(turn)
                # A file being put in may be sealed to a key from before: looked for first, by its name after.
                folder = io_path(self.root / WORKS)
                coming = any(HALF_WRITTEN.fullmatch(path.name) for path in folder.glob('??/.*')) if folder.is_dir() else False
                if not (held or coming or {path.name for path in self._works()} - done):
                    self._keep(finished, instead=value)
                    self._before = before if broken else []
            progress(len(done), len(done))
            return sorted(broken)

    def _still(self, turn):
        if turn != self._turn:
            raise Locked

    def _replaced(self, value, after, turn, private, before):
        with self._lock:
            self._still(turn)
            self._keep(after, instead=value)
            self._private, self._before = private, list(before)
            return after

    def _again(self, name, private, before, turn):
        with contextlib.suppress(Damaged):
            self._read(name, [private]).close()
            return                              # written again already, or put in since
        wrote, read = hashlib.sha256(), hashlib.sha256()
        target = io_path(self.path(name))
        aside = target.with_name('.' + secrets.token_hex(8))
        which = lambda info: (info.st_ino, info.st_size, info.st_mtime_ns)

        def pieces(stream):
            while piece := stream.read(ROOM * 16):
                self._still(turn)
                yield piece
        try:
            with self._read(name, before) as source, Writer(aside, TO_FOLDER, self._to(private.public_key()), name.encode()) as out:
                was = which(os.fstat(source._stream.fileno()))
                for piece in pieces(source):
                    wrote.update(piece)
                    out.write(piece)
            with self._read(name, [private], aside) as check:
                for piece in pieces(check):
                    read.update(piece)
            if wrote.digest() != read.digest():
                raise OSError('what was written again differs')
            with self._lock:
                self._still(turn)
                if which(target.stat()) == was:         # else removed or replaced meanwhile: that counts
                    shared_file.replace(aside, target, tries=1)
                    _settled(target.parent)
        finally:
            aside.unlink(missing_ok=True)

    # --- the files

    @staticmethod
    def _to(half):
        return lambda key, head: _suite().encrypt(key, half, info=b'freevideo private file' + head)

    def _seal_key(self, key, head):
        """To the open half the record names now, read once the half-written file is there: renew() keeps the former keys as
        long as it sees one."""
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
        return self._to(X25519PublicKey.from_public_bytes(bytes.fromhex(self._record()['open'])))(key, head)

    def _seal_known(self, key, head):
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
        if not self._half:
            raise KeysChanged
        return self._to(X25519PublicKey.from_public_bytes(bytes.fromhex(self._half)))(key, head)

    def create(self, name=None, known=False):
        """A sealed file being written; `.name` finds it again. Works while the folder is locked. After KeysChanged, `known`
        seals to the open half this process read before the record was changed: a film made meanwhile is not lost, nobody
        who changed the record can open it, and it opens once the person's own record is back."""
        name = name or secrets.token_hex(16)
        writer = Writer(self.path(name), TO_FOLDER, self._seal_known if known else self._seal_key, name.encode(), self._lock)
        writer.name = name
        return writer

    def path(self, name):
        if len(name) != 32 or not all(c in '0123456789abcdef' for c in name):
            raise ValueError('name')
        return self.root / WORKS / name[:2] / name

    def remove(self, name):
        with self._lock:
            io_path(self.path(name)).unlink(missing_ok=True)

    def _read(self, name, keys, path=None):
        from cryptography.exceptions import InvalidTag

        def key(kind, sealed, head):
            if kind != TO_FOLDER:
                raise Damaged
            for private in keys:
                with contextlib.suppress(InvalidTag, ValueError):
                    return _suite().decrypt(sealed, private, info=b'freevideo private file' + head)
            raise Damaged
        return Reader(path or self.path(name), key, name.encode())

    def open(self, name):
        with self._lock:
            if self._private is None:
                raise Locked
            reader = self._read(name, [self._private, *self._before])
            self._readers.add(reader)
            return reader

    def passing(self):
        return Passing(self.root)

    def clear_run(self):
        """What a film left that did not end: unreadable without a key that is gone; and files cut off half written. At a
        start, before any film."""
        folder = io_path(self.root / RUN)
        if os.path.islink(folder):
            os.unlink(folder)
        elif folder.exists():
            shutil.rmtree(folder)
        for folder in (io_path(self.root), *io_path(self.root / WORKS).glob('??')):
            if folder.is_dir() and not folder.is_symlink():
                for path in list(folder.iterdir()):
                    if HALF_WRITTEN.fullmatch(path.name) and path.is_file():
                        path.unlink(missing_ok=True)
