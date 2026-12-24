"""A stack as a short text to hand on, and back. Nothing here fetches, saves or puts anything on.

    FV-XXXX-XXXX-…    digits and capital letters without I, L, O and U; reading takes small letters, spaces and 0/O, 1/I/L.

Bytes: version | per piece: its code, the top bit set when details follow | 0, or 128 and the length and UTF-8 of the name |
the first 3 bytes of the SHA-256 of all before. Details: a byte whose low three bits say what they are (places, settings,
switched off) and whose others count the bytes that follow, so that a piece this FreeVideo does not know is stepped over and said
to be from a newer one. Places are a byte with a bit for each slot the piece lists; settings go to the end, each the number of
its name and its value.

The three bytes only catch a mistake in copying; they say nothing about who made the text. A piece's `code`, the order of its
`slots` and the order of its settings are therefore never changed, only added to (tests/test_accel_code.py keeps the list).

Never in it: who chose a piece, a path, a file's name, anything about the computer. A piece that did not come with FreeVideo
has no code and is left out, by name, for the page to say.
"""
import hashlib

from .accel_sets import named
from .schemes import read

VERSION = 1
HEAD = 'FV'
LETTERS = '0123456789ABCDEFGHJKMNPQRSTVWXYZ'
ALSO = str.maketrans('OIL', '011')
MOST_BYTES, MOST_PIECES = 4096, 32
PLACES, SETTINGS, OFF = 1, 2, 4
LONGEST = 31        # bytes the details of one piece may take
FINE = 10000        # settings are kept to four decimals


class Bad(ValueError):
    """`reason`: bad (not such a text, or copied with a mistake), newer (made by a newer FreeVideo in a way not known here) or
    long (too much for one text)."""
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


# ---- numbers ------------------------------------------------------------------------------------------------------

def _number(value):
    value = value * 2 if value >= 0 else -value * 2 - 1
    out = bytearray()
    while True:
        value, low = value >> 7, value & 127
        out.append(low | (128 if value else 0))
        if not value:
            return bytes(out)


class _Bytes:
    def __init__(self, raw):
        self.raw, self.at = raw, 0

    def take(self, count):
        if count < 0 or self.at + count > len(self.raw):
            raise Bad('bad')
        self.at += count
        return self.raw[self.at - count:self.at]

    def byte(self):
        return self.take(1)[0]

    def number(self):
        value = shift = 0
        while True:
            low = self.byte()
            value |= (low & 127) << shift
            if low < 128:
                return value >> 1 if value & 1 == 0 else -(value >> 1) - 1
            shift += 7
            if shift > 35:
                raise Bad('bad')

    def over(self):
        return self.at == len(self.raw)


# ---- settings -----------------------------------------------------------------------------------------------------

def _rules(data, identity):
    """The settings of a piece in the order their numbers go by: its own, then those of the slots it stands in."""
    piece, found = data['pieces'][identity], {}
    found.update(piece.get('params', {}))
    for spec in sorted(data['specs']):
        for slot in data['specs'][spec]['slots']:
            if slot['id'] in piece['slots']:
                for name, rule in slot['params'].items():
                    found.setdefault(name, rule)
    return found


def _write(rule, value):
    if rule['type'] == 'bool':
        return bytes([bool(value)])
    if rule['type'] == 'choice':
        return bytes([rule['choices'].index(value)])
    return _number(round(value * FINE) if rule['type'] == 'number' else value)


def _read(rule, source):
    if rule['type'] == 'bool':
        value = source.byte()
        if value > 1:
            raise Bad('bad')
        return bool(value)
    if rule['type'] == 'choice':
        at = source.byte()
        return rule['choices'][at] if at < len(rule['choices']) else None
    value = source.number()
    if rule['type'] == 'int':
        return value
    return value // FINE if value % FINE == 0 else value / FINE


# ---- the text -----------------------------------------------------------------------------------------------------

def _text(raw):
    bits = int.from_bytes(raw, 'big')
    count = (len(raw) * 8 + 4) // 5
    bits <<= count * 5 - len(raw) * 8
    letters = ''.join(LETTERS[bits >> 5 * (count - 1 - at) & 31] for at in range(count))
    return '-'.join([HEAD] + [letters[at:at + 4] for at in range(0, count, 4)])


def _raw(text):
    if not isinstance(text, str) or len(text) > MOST_BYTES * 2 + 4096:
        raise Bad('bad')
    letters = ''.join(ch for ch in text.upper() if not ch.isspace() and ch != '-')
    if not letters.startswith(HEAD):
        raise Bad('bad')
    letters = letters[len(HEAD):].translate(ALSO)
    if not letters or len(letters) * 5 // 8 > MOST_BYTES or any(ch not in LETTERS for ch in letters):
        raise Bad('bad')
    bits = 0
    for ch in letters:
        bits = bits << 5 | LETTERS.index(ch)
    count = len(letters) * 5 // 8
    spare = len(letters) * 5 - count * 8
    if spare >= 5 or bits & (1 << spare) - 1:
        raise Bad('bad')
    return (bits >> spare).to_bytes(count, 'big')


def write(data, stack, name=''):
    """(text, names or ids of what could not go along)."""
    rows, left = [], []
    for entry in stack:
        piece = data['pieces'].get(entry['id'])
        if piece is None or 'code' not in piece:
            left.append(piece['show']['name'] if piece else entry['id'])
            continue
        details = dict(params=entry.get('params', {}), on=entry.get('on', True))
        same = next((row for row in rows if row['id'] == entry['id'] and row['details'] == details), None)
        if same is None:
            rows.append(dict(id=entry['id'], details=details, slots=[entry['slot']]))
        else:
            same['slots'].append(entry['slot'])
    out = bytearray([VERSION])
    for row in rows:
        piece, rules = data['pieces'][row['id']], _rules(data, row['id'])
        order, flags, more = list(rules), 0, bytearray()
        if set(row['slots']) != set(piece['slots']):
            flags |= PLACES
            more.append(sum(1 << piece['slots'].index(slot) for slot in row['slots']))
        moved = {key: value for key, value in row['details']['params'].items() if value != rules[key]['default']}
        if moved:
            flags |= SETTINGS
            for setting, value in moved.items():
                more += bytes([order.index(setting)]) + _write(rules[setting], value)
        if not row['details']['on']:
            flags |= OFF
        if len(more) > LONGEST or len(rows) > MOST_PIECES:
            raise Bad('long')
        out += bytes([piece['code'] | 128, len(more) << 3 | flags]) + more if flags else bytes([piece['code']])
    words = named(name).encode('utf-8')
    out += bytes([128, len(words)]) + words if words else b'\0'
    return _text(bytes(out) + hashlib.sha256(out).digest()[:3]), left


def scan(data, text):
    """{stack, name, newer}: what a text says, checked by itself only; the engine still decides what runs here. `newer`: how many
    pieces this FreeVideo does not know. Bad when it is not such a text."""
    raw = _raw(text)
    if len(raw) < 5 or hashlib.sha256(raw[:-3]).digest()[:3] != raw[-3:]:
        raise Bad('bad')
    source = _Bytes(raw[:-3])
    if source.byte() != VERSION:
        raise Bad('newer')
    known = {piece['code']: identity for identity, piece in data['pieces'].items() if 'code' in piece}
    stack, newer, count = [], 0, 0
    while True:
        mark = source.byte()
        if mark in (0, 128):
            break
        count += 1
        if count > MOST_PIECES:
            raise Bad('bad')
        said = source.byte() if mark & 128 else 0
        more = _Bytes(source.take(said >> 3))
        identity = known.get(mark & 127)
        entries = _piece(data, identity, said & 7, more) if identity else None
        if entries is None:
            newer += 1
        else:
            stack += entries
    try:
        name = named(source.take(source.byte()).decode('utf-8')) if mark else ''
    except UnicodeDecodeError:
        raise Bad('bad') from None
    if not source.over():
        raise Bad('bad')
    return dict(stack=stack, name=name, newer=newer)


def _piece(data, identity, flags, more):
    """The entries of one piece, or None when it asks for something this FreeVideo does not have."""
    piece, slots, entry = data['pieces'][identity], None, {}
    if flags & PLACES:
        bits = more.byte()
        if not bits or bits >> len(piece['slots']):
            return None
        slots = [slot for at, slot in enumerate(piece['slots']) if bits >> at & 1]
    if flags & SETTINGS:
        rules, params = _rules(data, identity), {}
        order = list(rules)
        while not more.over():
            at = more.byte()
            if at >= len(order):
                return None
            value = _read(rules[order[at]], more)
            if value is None or not read.fits(rules[order[at]], value):
                return None
            params[order[at]] = value
        entry['params'] = params
    if flags & OFF:
        entry['on'] = False
    if not more.over():
        return None
    return [dict(slot=slot, id=identity, by='person', **entry) for slot in slots or piece['slots']]
