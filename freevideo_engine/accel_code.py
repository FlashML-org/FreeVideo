"""A stack as a short text to hand on, and back. Nothing here fetches, saves or puts anything on.

    FV-XXXX-XXXX-…    digits and capital letters without I, L, O and U; reading takes small letters, spaces and 0/O, 1/I/L.

Bytes: version | per piece: its code, the top bit set when details follow | 0, or 128 and the length and UTF-8 of the name |
the first 3 bytes of the SHA-256 of all before. Details: a byte whose low three bits say what they are (places, settings,
switched off) and whose others count the bytes that follow, so that a piece this FreeVideo does not know is stepped over and said
to be from a newer one. Places are a byte with a bit for each slot the piece lists; settings go to the end, each the number of
its name and its value.

The three bytes only catch a mistake in copying; they say nothing about who made the text. A piece's `code`, the order of its
`slots` and the order of its settings are therefore never changed, only added to (tests/test_accel_code.py keeps the list).

A piece that did not come with FreeVideo has no code. Behind the name, and then with version 2, each of them has a byte for its
slot. For one from a repository that is open to all, the top bit is set and what follows says where it is: the site, the
repository, the file, the first 8 bytes of its SHA-256, and its details as above. Of any other only the slot is said, for the
page to say that something is not in the code.

One that a plugin brings makes it version 3: in the place of the site stands 255, and behind it the plugin, the piece of it, what both are
called, and the details. Nothing of its code is in the text, and reading it installs nothing.

Never in it: who chose a piece, a path or a file's name of this computer, a token, anything about the computer.
"""
import hashlib
import re

from .accel_sets import OFFICIAL, named
from .schemes import read

VERSION, OPEN, BROUGHT = 1, 2, 3        # the second: with pieces that did not come with FreeVideo, the third: with one of a plugin
PLUGIN = 255
SLOTS = ('model', 'precision', 'attention_global', 'attention_window', 'attention_view', 'sampler', 'step_cache', 'step_rule')      # only added to
SITES = ('huggingface', 'modelscope')                                                                              # this one too
HEAD = 'FV'
LETTERS = '0123456789ABCDEFGHJKMNPQRSTVWXYZ'
ALSO = str.maketrans('OIL', '011')
MOST_BYTES, MOST_PIECES = 4096, 32
PLACES, SETTINGS, OFF = 1, 2, 4
LONGEST = 31        # bytes the details of one piece may take
FINE = 10000        # settings are kept to four decimals


REPO = re.compile(r'[A-Za-z0-9][\w.-]{0,95}/[A-Za-z0-9][\w.-]{0,95}', re.ASCII)


SHORT = re.compile(r'[a-z0-9][a-z0-9._-]{0,40}', re.ASCII)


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


def _details(data, row):
    """(flags, bytes) of what a piece's row says beside its code."""
    piece, rules = data['pieces'][row['id']], _rules(data, row['id'])
    order, flags, more = list(rules), 0, bytearray()
    if set(row['slots']) != set(piece['slots']):
        flags |= PLACES
        more.append(sum(1 << piece['slots'].index(slot) for slot in row['slots']))
    said = row['details']['params']
    # With other steps than the usual ones two passes are only there where they are named (resolve._one_pass).
    named_steps = 'steps' in said and said['steps'] != rules['steps']['default']
    moved = {key: value for key, value in said.items() if value != rules[key]['default'] or key == 'two_pass' and named_steps}
    if moved:
        flags |= SETTINGS
        for setting, value in moved.items():
            more += bytes([order.index(setting)]) + _write(rules[setting], value)
    if not row['details']['on']:
        flags |= OFF
    if len(more) > LONGEST:
        raise Bad('long')
    return flags, more


def _elsewhere(data, entry):
    """The bytes that say where a piece from a repository is; None when it cannot be said so."""
    source = data['pieces'][entry['id']].get('source') or {}
    repo, file = str(source.get('repo') or '').encode('utf-8'), str(source.get('file') or '').encode('utf-8')
    if source.get('host') not in SITES or not 0 < len(repo) < 256 or not 0 < len(file) < 256:
        return None
    flags, more = _details(data, dict(id=entry['id'], slots=data['pieces'][entry['id']]['slots'], details=dict(params=entry.get('params', {}), on=entry.get('on', True))))
    return bytes([SITES.index(source['host']), len(repo)]) + repo + bytes([len(file)]) + file + bytes.fromhex(source['sha256'][:16]) + bytes([len(more) << 3 | flags]) + more


def _of_plugin(data, entry):
    """The bytes that say which piece of which plugin it is."""
    piece = data['pieces'][entry['id']]
    said = piece['brought']
    flags, more = _details(data, dict(id=entry['id'], slots=piece['slots'], details=dict(params=entry.get('params', {}), on=entry.get('on', True))))
    words = [said['plugin'], entry['id'].rpartition('/')[2], named(piece['show']['name']), named(said['title']['name'])]
    return bytes([PLUGIN]) + b''.join(bytes([len(one)]) + one for one in (word.encode('utf-8')[:255] for word in words)) + bytes([len(more) << 3 | flags]) + more


def write(data, stack, name='', shared=()):
    """(text, names or ids of what could not go along). `shared`: the pieces that anyone can fetch from where they came from."""
    rows, left, beside, plugins = [], [], bytearray(), False
    for entry in stack:
        piece = data['pieces'].get(entry['id'])
        if piece is None or 'code' not in piece:
            brought = piece is not None and 'brought' in piece
            where = _of_plugin(data, entry) if brought else _elsewhere(data, entry) if piece is not None and entry['id'] in shared else None
            plugins = plugins or brought
            if where is None:
                left.append(piece['show']['name'] if piece else entry['id'])
            if entry['slot'] in SLOTS:
                beside += bytes([SLOTS.index(entry['slot']) | (128 if where else 0)]) + (where or b'')
            continue
        details = dict(params=entry.get('params', {}), on=entry.get('on', True))
        same = next((row for row in rows if row['id'] == entry['id'] and row['details'] == details), None)
        if same is None:
            rows.append(dict(id=entry['id'], details=details, slots=[entry['slot']]))
        else:
            same['slots'].append(entry['slot'])
    out = bytearray([BROUGHT if plugins else OPEN if beside else VERSION])
    for row in rows:
        piece, (flags, more) = data['pieces'][row['id']], _details(data, row)
        if len(rows) > MOST_PIECES:
            raise Bad('long')
        out += bytes([piece['code'] | 128, len(more) << 3 | flags]) + more if flags else bytes([piece['code']])
    words = named(name).encode('utf-8')
    out += bytes([128, len(words)]) + words if words else b'\0'
    out += beside
    return _text(bytes(out) + hashlib.sha256(out).digest()[:3]), left


def scan(data, text):
    """{stack, name, newer, beside, left}: what a text says, checked by itself only; the engine still decides what runs here.
    `newer`: how many pieces this FreeVideo does not know; `brought`: those of plugins; `beside`: those to be looked for elsewhere (entries_of says what they
    become once they are found); `left`: the slots of those that are not in it. Bad when it is not such a text."""
    raw = _raw(text)
    if len(raw) < 5 or hashlib.sha256(raw[:-3]).digest()[:3] != raw[-3:]:
        raise Bad('bad')
    source = _Bytes(raw[:-3])
    version = source.byte()
    if version not in (VERSION, OPEN, BROUGHT):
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
    beside, left, brought = [], [], []
    while version != VERSION and not source.over():
        mark = source.byte()
        if mark & 127 >= len(SLOTS) or len(beside) + len(left) + len(brought) > MOST_PIECES:
            raise Bad('newer')
        if mark < 128:
            left.append(SLOTS[mark])
            continue
        site = source.byte()
        if site == PLUGIN and version == BROUGHT:
            try:
                plugin, piece, called, title = (source.take(source.byte()).decode('utf-8') for _ in range(4))
            except UnicodeDecodeError:
                raise Bad('bad') from None
            said = source.byte()
            if not REPO.fullmatch(plugin) or not SHORT.fullmatch(piece):
                raise Bad('bad')
            called, title = ('' if OFFICIAL.search(text) else named(text) for text in (called, title))     # anybody can write a code
            brought.append(dict(slot=SLOTS[mark & 127], id='%s%s/%s' % (read.PLUGIN, plugin, piece), plugin=plugin, name=called or piece, title=title or plugin,
                                details=(said & 7, source.take(said >> 3))))
            continue
        try:
            repo, file = (source.take(source.byte()).decode('utf-8') for _ in range(2))
        except UnicodeDecodeError:
            raise Bad('bad') from None
        sha256, said = source.take(8).hex(), source.byte()
        details = source.take(said >> 3)
        if site >= len(SITES):
            raise Bad('newer')
        if not REPO.fullmatch(repo) or not file.isprintable() or any(part in ('', '.', '..') for part in file.split('/')) or '\\' in file or not file.lower().endswith('.safetensors'):
            raise Bad('bad')
        beside.append(dict(slot=SLOTS[mark & 127], host=SITES[site], repo=repo, file=file, sha256=sha256, details=(said & 7, details)))
    if not source.over():
        raise Bad('bad')
    return dict(stack=stack, name=name, newer=newer, beside=beside, left=left, brought=brought)


def address_of(row):
    """The link of one of scan()'s `beside`, as a person would paste it."""
    from urllib.parse import quote
    site = 'https://huggingface.co/%s/blob/main/%s' if row['host'] == 'huggingface' else 'https://modelscope.cn/models/%s/resolve/master/%s'
    return site % (row['repo'], quote(row['file']))


def entries_of(data, row, identity):
    """The entries of one of scan()'s `beside`, now that it is the piece `identity` of the data; None when its settings do not fit."""
    flags, details = row['details']
    try:
        return _piece(data, identity, flags, _Bytes(details))
    except Bad:
        return None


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
