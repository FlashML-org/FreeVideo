"""Addresses of a router or a container that lead to this computer, allowed by the person at it (#1586).

A device that comes through such a mapping says an address this computer does not have, and the proxy (access_proxy) lets
nobody in under a name it does not know: only the person can say it is theirs. Two private files, one writer each:

- lan-asking.json, by the proxy: the addresses a signed-in device came by, waiting for an answer. Emptied when it starts.
- lan-addresses.json, on this computer only (the page's phone panel through lan_page, `freevideo allow-address`): the
  addresses allowed, and for a day the ones the person chose to ignore or took back.

An address is a number of a private network with its port. Never a name: another website can point its own name here, not
a number. Being allowed lets nobody in by itself, the link's key or the password is asked for all the same.
"""
import ipaddress
import json
import logging
import re
import time

from . import lan_password, shared_file

ALLOWED_FILE, ASKING_FILE = 'lan-addresses.json', 'lan-asking.json'
# Each is allowed by the person one by one. 100 is what the file has room for: a version that reads 16 KB of it, as every one
# before this did, takes a longer file for an empty one.
ALLOWED_MOST, ASKING_MOST, ANSWERS_KEPT = 100, 4, 32
KEPT_SECONDS = 24 * 3600
# What routers, containers and private networks between computers (100.64/10) give out. Not this device itself (127/8).
NETWORKS = tuple(ipaddress.ip_network(each) for each in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '100.64.0.0/10', 'fc00::/7'))
SHAPE = re.compile(r'(?:([0-9.]{7,15})|\[([0-9A-Fa-f:.]{2,45})\])(?::([0-9]{1,5}))?')


def parse(text, port=None):
    """'10.20.30.19:8190' as it is kept, or None for anything but the number of a private network and a port (`port` where
    none is said)."""
    found = SHAPE.fullmatch(text) if isinstance(text, str) else None
    if found is None:
        return None
    try:
        number, port = ipaddress.ip_address(found[1] or found[2]), int(found[3] or port or 0)
    except ValueError:
        return None
    if not 0 < port < 65536 or not any(number.version == each.version and number in each for each in NETWORKS):
        return None
    return ('%s:%d' if number.version == 4 else '[%s]:%d') % (number, port)


def file(engine, name):
    return lan_password.path(engine).with_name(name)


def load(engine, name, strict=False):
    """{address: time} of each part of a file; an unreadable one allows nothing and asks nothing. With ``strict``, for a
    file that is written back, one that is there and cannot be read is an error."""
    def text():
        with file(engine, name).open(encoding='utf-8') as stream:
            return stream.read(16384)
    try:
        value = json.loads(shared_file.patiently(text) if strict else text())
        return {part: {address: float(at) for address, at in rows.items() if parse(address) == address and type(at) in (int, float)}
                for part, rows in value.items() if isinstance(rows, dict)}
    except (OSError, ValueError, AttributeError, RecursionError) as error:
        if strict and isinstance(error, OSError) and not isinstance(error, FileNotFoundError):
            raise
        return {}


def kept(rows, now):
    return {address: at for address, at in (rows or {}).items() if 0 <= now - at < KEPT_SECONDS}


def allowed(engine):
    return list(load(engine, ALLOWED_FILE).get('allowed', {}))[:ALLOWED_MOST]


def view(engine, now=None):
    """What the phone panel shows: the addresses waiting for an answer, in the order they first came, and the ones allowed."""
    now = time.time() if now is None else now
    said = load(engine, ALLOWED_FILE)
    ignored, those = kept(said.get('ignored'), now), list(said.get('allowed', {}))[:ALLOWED_MOST]
    removed = said.get('removed', {})        # one that was taken back asks again only when a device came by it since
    asking = kept(load(engine, ASKING_FILE).get('asking'), now).items()
    return dict(asking=[address for address, at in asking if address not in ignored and address not in those and at > removed.get(address, 0)][:ASKING_MOST],
                addresses=those, addresses_most=ALLOWED_MOST)


class Full(ValueError):
    """ALLOWED_MOST are allowed already."""


def decide(engine, action, address, now=None):
    """allow | remove | ignore | unignore one address; the caller holds the settings' lock (launcher_settings.Store.exclusive)."""
    now = time.time() if now is None else now
    said = load(engine, ALLOWED_FILE, strict=True)
    those, ignored, removed = said.get('allowed', {}), kept(said.get('ignored'), now), kept(said.get('removed'), now)
    if action == 'allow':
        if address not in those and len(those) >= ALLOWED_MOST:
            raise Full()
        those.setdefault(address, now)
        ignored.pop(address, None)
    elif action == 'remove':
        if those.pop(address, None) is not None:
            removed[address] = now
    elif action == 'ignore':
        ignored[address] = now
    else:
        ignored.pop(address, None)
    ignored, removed = (dict(sorted(rows.items(), key=lambda row: row[1])[-ANSWERS_KEPT:]) for rows in (ignored, removed))
    lan_password.save_private(file(engine, ALLOWED_FILE), dict(version=1, allowed=those, ignored=ignored, removed=removed))


class Door:
    """The proxy's side: which addresses are allowed now (read again whenever the file changes), and which ask."""
    def __init__(self, engine):
        self.engine, self.signature, self.those, self.rows = engine, None, frozenset(), {}
        if engine is None:
            return
        try:
            file(engine, ASKING_FILE).unlink(missing_ok=True)
        except OSError:         # another program reads it just now
            try:
                self.keep({})
            except OSError as error:
                logging.getLogger(__name__).warning('[FreeVideo] The addresses that waited before could not be forgotten (%s).', type(error).__name__)

    def allows(self, address):
        if self.engine is None or address is None:
            return False
        try:
            info = file(self.engine, ALLOWED_FILE).stat()
            signature = info.st_mtime_ns, info.st_ino, info.st_size
        except OSError:
            signature = None
        if signature != self.signature:
            self.those = frozenset(allowed(self.engine)) if signature else frozenset()
            self.signature = signature
        return address in self.those

    def keep(self, rows):
        lan_password.save_private(file(self.engine, ASKING_FILE), dict(version=1, asking=rows))
        self.rows = rows        # only once it is written: what could not be is tried again

    def ask(self, address, now):
        """A signed-in device came by this address: the person is asked about it for a day from the last time."""
        rows = {**kept(self.rows, now), address: now}        # one that is there keeps its place in the panel
        while len(rows) > ASKING_MOST:
            del rows[min(rows, key=rows.get)]
        self.keep(rows)

    def still(self, address, now):
        """A device's page still waits. It is asked about again when that was lost (FreeVideo was started again, the file could
        not be written), but takes nobody else's place."""
        rows = kept(self.rows, now)
        if address not in rows and len(rows) < ASKING_MOST:
            self.keep({**rows, address: now})
