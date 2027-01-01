"""The font files of a plugin that goes public: each named in plugin.json with a licence that lets it be passed on.

    "fonts": [{"file": "fonts/title.ttf", "licence": "OFL-1.1", "source": "https://…", "text": "fonts/OFL.txt"}]

problems(files, fonts, …) reads what the plugin brings and says what stands in the way, each {code, file, name, …}; a font without
a row is one too. A font is a stranger's file: only its table list, OS/2 and name are read, with limits, and nothing is
drawn with it. Whose word counts for the licence is the font's own (its name table), since anyone can put a licence text
beside it. The font and its licence text go out byte for byte or not at all: a changed copy would break the licence.
The registry's checks run the same code. Standard library only.
"""
from __future__ import annotations

import re
import struct
from pathlib import PurePosixPath

from .plugin_privacy import EMAIL
from .plugin_registry import FONT_SOURCE, plain_text
from .plugin_rules import MAX_ARCHIVE_BYTES

KINDS = ('.ttf', '.otf')          # not .woff2: its tables are packed, so nothing below could look into it; not .ttc: several fonts in one file
MOST = 100                        # far above any real plugin: only a wrong list is stopped
MOST_BYTES = MOST_ALL = MAX_ARCHIVE_BYTES      # one by itself, and all together: as much as a plugin may be packed
TABLES, NAMES, NAME_BYTES = 64, 1000, 64 * 1024
STARTS = (b'\0\1\0\0', b'OTTO', b'true')
# {licence: (what its text must hold, what a font's own licence line or address holds)}
LICENCES = {
    'OFL-1.1': (('sil open font license version 1.1', 'permission is hereby granted, free of charge, to any person obtaining a copy of the font software'),
                ('open font license', 'sil ofl', 'scripts.sil.org/ofl', 'openfontlicense.org')),
    'Apache-2.0': (('apache license version 2.0', 'terms and conditions for use, reproduction, and distribution'),
                   ('apache license', 'apache.org/licenses/license-2.0')),
    'MIT': (('permission is hereby granted, free of charge, to any person obtaining a copy of this software', 'the software is provided "as is"'),
            ('mit license', 'opensource.org/licenses/mit', 'opensource.org/license/mit')),
    'CC0-1.0': (('cc0 1.0 universal', 'affirmer'), ('cc0', 'creativecommons.org/publicdomain/zero')),
    'UFL-1.0': (('ubuntu font licence version 1.0', 'permission is hereby granted, free of charge'), ('ubuntu font licence', 'ubuntu font license')),
}
SHOWN_IDS = {0: 'copyright', 1: 'family', 13: 'licence', 14: 'licence_url'}
# The name of a licence text: never a file the plugin's code or description is in, since this one goes out unread but for keys.
TEXT_NAME = re.compile(r'(?i)(?!readme|plugin\.json)(?:[\w .()-]+\.(?:txt|md)|(?:licen[cs]e|copying|ofl|ufl|cc0|notice)[\w-]*)')
# A path of somebody's computer in a font's bytes. Long enough that outlines do not look like one by chance.
HOMES = re.compile(r'(?i)[a-z]:[\\/]users[\\/]|/home/[^/\s]|/users/[^/\s]|/volumes/[^/\s]|/private/var/|/var/folders/')
DRIVE = re.compile(r'(?<![A-Za-z0-9])[A-Za-z]:[\\/][ -~]{10,}')


def is_font(name, data=b''):
    """Whether this is a font by its name or by its first bytes."""
    return PurePosixPath(name).suffix.lower() in KINDS + ('.ttc', '.woff', '.woff2') or data[:4] in STARTS[:2] + (b'ttcf', b'wOFF', b'wOF2')


def read(data):
    """{copyright, family, licence, licence_url: [texts], names: [every text], no_embedding: bool}, or None when it is not
    a whole font."""
    try:
        return _read(data)
    except (struct.error, IndexError, UnicodeDecodeError):
        return None


def _read(data):
    if data[:4] not in STARTS:
        return None
    count = struct.unpack_from('>H', data, 4)[0]
    if not 1 <= count <= TABLES or 12 + 16 * count > len(data):
        return None
    tables, ends = {}, []
    for i in range(count):
        tag, _, start, size = struct.unpack_from('>4sIII', data, 12 + 16 * i)
        if tag in tables or start < 12 + 16 * count or start + size > len(data):
            return None
        tables[tag] = (start, size)
        if size:
            ends.append((start, start + size))
    ends.sort()
    if any(after[0] < before[1] for before, after in zip(ends, ends[1:])):
        return None
    if not {b'name', b'OS/2', b'head', b'cmap'} <= set(tables) or tables[b'OS/2'][1] < 10:
        return None
    start, size = tables[b'name']
    _, rows, texts = struct.unpack_from('>HHH', data, start)
    if not 1 <= rows <= NAMES or 6 + 12 * rows > size:
        return None
    found = dict({kind: [] for kind in SHOWN_IDS.values()}, names=[])
    for i in range(rows):
        platform, _, _, number, length, at = struct.unpack_from('>6H', data, start + 6 + 12 * i)
        if length > NAME_BYTES or texts + at + length > size:
            return None
        raw = data[start + texts + at:start + texts + at + length]
        text = ' '.join(raw.decode('mac_roman' if platform == 1 else 'utf-16-be', 'replace').replace('\0', '').split())
        if text and text not in found['names']:
            found['names'].append(text)
        kind = SHOWN_IDS.get(number)
        if kind and text and text not in found[kind]:
            found[kind].append(text)
    # Embedding (OS/2 fsType): the lowest four bits are one choice; 2 alone says "restricted licence, no embedding".
    found['no_embedding'] = struct.unpack_from('>H', data, tables[b'OS/2'][0] + 8)[0] & 0x0f == 2
    return found


def says(found):
    """The licences of LICENCES a font names itself."""
    own = ' '.join(found['licence'] + found['licence_url']).lower()
    return {licence for licence, (_, marks) in LICENCES.items() if any(re.search(r'(?<![a-z0-9])%s(?![a-z0-9])' % re.escape(mark), own) for mark in marks)}


def text_is(licence, data):
    """Whether this file is that licence's text."""
    if len(data) > 200_000:
        return False
    flat = ' '.join(re.sub(r'[*_#=-]{2,}', ' ', data.decode('utf-8', 'replace')).lower().replace(',', ', ').split()).replace(' ,', ',')
    flat = flat.replace('“', '"').replace('”', '"')
    plain = flat.replace('license, version', 'license version')
    return all(mark in flat or mark in plain for mark in LICENCES[licence][0])


def private_in(data, words=(), emails=()):
    """'path', 'user' or 'email' when a file's bytes hold a path of somebody's computer, one of `words` (the user's and the
    computer's names) or one of the author's own `emails`, written in any of the ways fonts write text; else None."""
    lower = data.lower()
    for kind, wanted in (('user', [w for w in words if len(w) >= 5]), ('email', emails)):      # a shorter name turns up in outlines by chance
        for word in wanted:
            if any(word.lower().encode(way) in lower for way in ('utf-8', 'utf-16-be', 'utf-16-le')):
                return kind
    runs = [run.decode('ascii') for run in re.findall(rb'[ -~]{8,}', data)]
    runs += [run[0::2].decode('ascii') for run in re.findall(rb'(?:[ -~]\0){8,}', data)]
    runs += [run[1::2].decode('ascii') for run in re.findall(rb'(?:\0[ -~]){8,}', data)]
    return 'path' if any(HOMES.search(run) or DRIVE.search(run) for run in runs) else None


def declared(value):
    """The `fonts` of a plugin.json, checked; ValueError says what is wrong with them."""
    rows = value.get('fonts') if isinstance(value, dict) else None
    if rows is None:
        return []
    if not isinstance(rows, list) or not rows or len(rows) > MOST:
        raise ValueError('fonts is a list of up to %d fonts' % MOST)
    for row in rows:
        if not isinstance(row, dict) or set(row) - {'file', 'licence', 'source', 'text'} or not all(isinstance(row.get(key), str) for key in ('file', 'licence', 'text')):
            raise ValueError('each font is {"file", "licence", "text", "source"}')
        if any(isinstance(text, str) and plain_text(text) != text for text in row.values()):
            raise ValueError('a font has a hidden character in its file, licence, text or source')
        for key in ('file', 'text'):
            path = PurePosixPath(row[key])
            if path.is_absolute() or '..' in path.parts or '\\' in row[key] or ':' in row[key] or path.as_posix() != row[key]:
                raise ValueError('a font and its licence text are files in the plugin folder')
        if row['licence'] not in LICENCES:
            raise ValueError('the licence of a font is one of %s' % ', '.join(LICENCES))
        if 'source' in row and not FONT_SOURCE.fullmatch(row['source'] if isinstance(row['source'], str) else ''):
            raise ValueError('the source of a font is an https:// address')
    if len({row['file'] for row in rows}) != len(rows):
        raise ValueError('a font is named twice')
    if not all(TEXT_NAME.fullmatch(PurePosixPath(row['text']).name) for row in rows) or {row['file'] for row in rows} & {row['text'] for row in rows}:
        raise ValueError('the licence text of a font is a .txt or .md file, or one named LICENSE or OFL')
    return [dict(row) for row in rows]


def problems(files, fonts, *, words=(), emails=(), sizes=()):
    """(what stands in the way, what the author is shown). `files`: {path: bytes} of the plugin; `fonts`: declared()'s; `sizes`:
    {path: bytes in all} of files too big to be read whole, `files` having their beginning."""
    wrong, shown, named = [], [], {row['file']: row for row in fonts}
    say = lambda code, file, **more: wrong.append(dict(dict(code=code, file=file, name=PurePosixPath(file).name), **more))
    size_of = lambda name: dict(sizes).get(name, len(files.get(name, b'')))
    called = lambda found: {'name': found['family'][0][:80]} if found and found['family'] else {}
    for name in sorted(files):
        if name not in named and is_font(name, files[name]):
            say('font_not_named', name, **called(read(files[name])))
    if (size := sum(map(size_of, named))) > MOST_ALL and not any(size_of(name) > MOST_BYTES for name in named):      # else that one says it
        say('fonts_too_big', next(iter(named)), limit=MOST_ALL, size=size)
    for name, row in named.items():
        data, text = files.get(name), files.get(row['text'])
        if data is None or text is None:
            say('font_missing', name if data is None else row['text'])
            continue
        if PurePosixPath(name).suffix.lower() not in KINDS:
            say('font_kind', name)
            continue
        if size_of(name) > MOST_BYTES:
            say('font_too_big', name, limit=MOST_BYTES, size=size_of(name))
            continue
        found = read(data)
        if found is None:
            say('not_a_font', name)
            continue
        own, line = says(found), found['licence'] + found['licence_url']
        if not text_is(row['licence'], text) and not (own and row['licence'] not in own):      # another licence is named: that is said below, not that its text is missing
            say('font_text', row['text'], licence=row['licence'], **called(found))
        if own and row['licence'] not in own or line and not own or found['no_embedding'] and row['licence'] not in own:
            say('font_licence', name, licence=row['licence'], own=min(own, default=None), says=min(own, default='another licence' if line else 'no licence'), **called(found))
        for path, bytes_ in ((name, data), (row['text'], text)):
            private = private_in(bytes_, words, emails)
            # The names a font writes of itself are few: there a short user name counts too.
            if private is None and path == name and any(re.search(r'(?<!\w)%s(?!\w)' % re.escape(word), one, re.I) for word in words if len(word) >= 3 for one in found['names']):
                private = 'user'
            if private:
                say('font_private', path, what=private, **called(found))
        shown.append(dict(file=name, licence=row['licence'], family=(found['family'] or [''])[0][:80], copyright=(found['copyright'] or [''])[0][:300],
                          source=row.get('source'), emails=sorted({mail for one in found['names'] + [text.decode('utf-8', 'replace')] for mail in EMAIL.findall(one)})[:5],
                          no_embedding=found['no_embedding'], unsaid=not own))
    return wrong, shown


def told(problem):
    """A problem as the author's page gets it: {file, name, why, licence?, own?, most?, size?}; `own` is the licence the font
    states, only one known here, and never its words; the sizes in MB."""
    out = dict(file=problem['file'], name=problem['name'], why=problem['code'])
    out.update((key, problem[key]) for key in ('licence', 'own') if problem.get(key))
    out.update((key, -(-problem[held] // 1048576)) for key, held in (('most', 'limit'), ('size', 'size')) if problem.get(held))
    return out


def listed(files, fonts):
    """[{name, licence, source?}] for the plugin's page in the directory: what the plugin declares, each by its font's own name."""
    out = []
    for row in fonts:
        found = read(files.get(row['file'], b''))
        name = ' '.join(plain_text((found or {}).get('family', [''])[0] if found and found['family'] else '').split())[:80].strip()
        out.append(dict(name=name or PurePosixPath(row['file']).name[:80], licence=row['licence'], **({'source': row['source']} if row.get('source') else {})))
    return out


def sentence(problem):
    """What a problem says, for whoever writes the plugin and for the assistant: of what a font says of itself only a licence known here,
    never its words, which are a stranger's. The file's name is as it is: whoever hands this to an assistant makes it plain first."""
    return {
        'font_not_named': '{file} is not named under fonts in plugin.json, with its licence',
        'fonts_too_big': 'the fonts are over {mb} MB together',
        'font_too_big': '{file} is over {mb} MB',
        'font_missing': '{file} is not among the plugin files',
        'font_kind': '{file} is not a .ttf or .otf file',
        'not_a_font': '{file} cannot be read as a font',
        'font_text': '{file} is not the text of {licence}',
        'font_licence': '{file} does not say itself that it is under {licence} (it says: {says})',
        'font_private': '{file} holds a file path, a user name or an address of this computer',
    }[problem['code']].format(file=problem['file'], mb=problem.get('limit', 0) // 1048576, licence=problem.get('licence'), says=problem.get('says'))
