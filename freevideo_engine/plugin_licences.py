"""What a project's licence allows a port to do. A fixed table
from SPDX identifiers to one of three answers; the AI explains the answer and never changes it.

    PORT        permissive: port it, keep the licence file, NOTICE and copyright lines as they are
    SAME        copyleft: the port has the same licence, and the plugin list does not take it (listed(); said before it is made)
    AUTHOR      no licence, a licence with use limits, or one not known here: only the original author publishes it

decide(found) takes every licence found in a project (the repository's, the files', the subfolders') and gives the
strictest answer with the licence it comes from.
"""
from __future__ import annotations

import re

PORT, SAME, AUTHOR = 'port', 'same', 'author'

PERMISSIVE = {'MIT', 'MIT-0', 'BSD-2-Clause', 'BSD-3-Clause', 'BSD-3-Clause-Clear', 'ISC', 'Zlib', '0BSD', 'Unlicense',
              'Apache-2.0', 'PSF-2.0', 'Python-2.0', 'CC0-1.0', 'BSL-1.0', 'NCSA', 'X11', 'MPL-2.0'}
COPYLEFT = {'GPL-2.0', 'GPL-2.0-only', 'GPL-2.0-or-later', 'GPL-3.0', 'GPL-3.0-only', 'GPL-3.0-or-later',
            'AGPL-3.0', 'AGPL-3.0-only', 'AGPL-3.0-or-later', 'LGPL-2.1', 'LGPL-2.1-only', 'LGPL-2.1-or-later',
            'LGPL-3.0', 'LGPL-3.0-only', 'LGPL-3.0-or-later'}
# Everything else is AUTHOR: NOASSERTION/other, CC-BY-NC-*, OpenRAIL, research-only and custom model licences, none.
_RANK = {PORT: 0, SAME: 1, AUTHOR: 2}


def kind(spdx):
    """PORT, SAME or AUTHOR for one SPDX identifier (None or '' = no licence = AUTHOR)."""
    spdx = (spdx or '').strip()
    if spdx in PERMISSIVE:
        return PORT
    if spdx in COPYLEFT:
        return SAME
    return AUTHOR


def listed(spdx):
    """Whether the plugin list takes a plugin under this licence. Permissive ones only, not the
    GPL, AGPL or LGPL: a plugin runs inside FreeVideo, and the registry hands copies on. On one's own computer a plugin may have any licence."""
    return kind(spdx) == PORT


def _base(spdx):
    """The licence without -only, -or-later or +: one licence for the answer."""
    for tail in ('-only', '-or-later', '+'):
        if spdx.endswith(tail):
            return spdx[:-len(tail)]
    return spdx


def decide(found):
    """(answer, licence) for every licence found in a project: the strictest answer, and the licence it comes from.
    Nothing found: (AUTHOR, None). Copyleft (conservative):
    - one copyleft licence (its -only/-or-later variants count as one): SAME under it;
    - GPL with LGPL: SAME under that GPL (LGPL code may be carried on under the GPL), except GPL-2.0 with LGPL-3.0;
    - any other mix of copyleft licences (two GPL versions, AGPL with GPL, LGPL-2.1 with LGPL-3.0): AUTHOR;
    - GPL-2.0 that is not "or later" with Apache-2.0 (the two do not combine): AUTHOR."""
    found = [f.strip() for f in found or () if isinstance(f, str) and f.strip()] or [None]
    worst = max(found, key=lambda f: (_RANK[kind(f)], f or ''))
    answer = kind(worst)
    if answer == SAME:
        copyleft = sorted({f for f in found if kind(f) == SAME})
        bases = {_base(f) for f in copyleft}
        if len(bases) > 1:
            gpl = {b for b in bases if b.startswith('GPL-')}
            lgpl = {b for b in bases if b.startswith('LGPL-')}
            if bases != gpl | lgpl or len(gpl) != 1 or ('GPL-2.0' in gpl and 'LGPL-3.0' in lgpl):
                return AUTHOR, worst
            worst = max(f for f in copyleft if f.startswith('GPL-'))
        if _base(worst) == 'GPL-2.0' and not worst.endswith(('-or-later', '+')) and 'Apache-2.0' in found:
            return AUTHOR, worst
    if answer == PORT:
        # The port carries the main licence: Apache-2.0 over MIT when both (its NOTICE rules are the stricter).
        order = ['Apache-2.0', 'MPL-2.0']
        worst = next((o for o in order if o in found), found[0])
    return answer, worst


# ------------------------------------------------------------------ which licence a text is
READ_CAP = 256 * 1024          # characters read of one licence text


def _flat(text):
    return re.sub(r'\s+', ' ', text.lower())


# (spdx, every phrase must be in the text); the first row that matches wins, strictest first.
FINGERPRINTS = [
    ('AGPL-3.0', ('gnu affero general public license version 3',)),
    ('AGPL-3.0', ('gnu affero general public license as published', 'version 3')),
    ('LGPL-3.0', ('gnu lesser general public license version 3',)),
    ('LGPL-2.1', ('gnu lesser general public license version 2.1',)),
    ('LGPL-3.0', ('gnu lesser general public license as published', 'version 3')),
    ('LGPL-2.1', ('gnu lesser general public license as published', 'version 2.1')),
    ('GPL-3.0', ('gnu general public license version 3',)),
    ('GPL-2.0', ('gnu general public license version 2',)),
    ('GPL-3.0', ('gnu general public license as published', 'version 3')),
    ('GPL-2.0', ('gnu general public license as published', 'version 2')),
    ('CC-BY-NC-SA-4.0', ('attribution-noncommercial-sharealike 4.0',)),
    ('CC-BY-NC-4.0', ('attribution-noncommercial 4.0',)),
    ('MPL-2.0', ('mozilla public license version 2.0',)),
    ('MPL-2.0', ('mozilla public license, v. 2.0',)),
    ('Apache-2.0', ('apache license', 'version 2.0')),
    ('BSD-3-Clause', ('redistribution and use in source and binary forms', 'neither the name')),
    ('BSD-3-Clause', ('redistribution and use in source and binary forms', 'may be used to endorse or promote')),
    ('BSD-2-Clause', ('redistribution and use in source and binary forms',)),
    ('MIT', ('permission is hereby granted, free of charge, to any person obtaining a copy',)),
    ('ISC', ('permission to use, copy, modify, and/or distribute this software for any purpose',)),
    ('ISC', ('permission to use, copy, modify, and distribute this software for any purpose',)),
    ('Unlicense', ('this is free and unencumbered software released into the public domain',)),
]
KNOWN = {s.lower(): s for s in PERMISSIVE | COPYLEFT}
KNOWN.update({s.lower(): s for s, _ in FINGERPRINTS})
ALIASES = {'mit license': 'MIT', 'the mit license': 'MIT', 'apache 2.0': 'Apache-2.0', 'apache-2': 'Apache-2.0',
           'apache 2': 'Apache-2.0', 'apache license 2.0': 'Apache-2.0', 'apache license, version 2.0': 'Apache-2.0',
           'apache software license': 'Apache-2.0', 'bsd 3-clause': 'BSD-3-Clause', 'bsd-3': 'BSD-3-Clause',
           'bsd 2-clause': 'BSD-2-Clause', 'bsd-2': 'BSD-2-Clause', 'gplv3': 'GPL-3.0', 'gpl-3': 'GPL-3.0',
           'gpl v3': 'GPL-3.0', 'gplv2': 'GPL-2.0', 'gpl-2': 'GPL-2.0', 'agplv3': 'AGPL-3.0', 'lgplv3': 'LGPL-3.0',
           'mpl 2.0': 'MPL-2.0', 'isc license': 'ISC', 'the unlicense': 'Unlicense'}


def fingerprint(text):
    """The SPDX id of a licence text, or 'unknown'."""
    flat = _flat(text[:READ_CAP])
    return next((spdx for spdx, phrases in FINGERPRINTS if all(p in flat for p in phrases)), 'unknown')


def spdx_expression(text):
    """The licences an SPDX expression asks for: 'A OR B' takes the less strict, 'A AND B' both, 'WITH x' is dropped."""
    text = re.sub(r'[()]', ' ', text or '').strip()
    out = []
    for part in re.split(r'\s+AND\s+', text, flags=re.I):
        choices = []
        for choice in re.split(r'\s+OR\s+', part, flags=re.I):
            choice = re.split(r'\s+WITH\s+', choice.strip(), flags=re.I)[0].strip()
            if choice:
                plus = choice.endswith('+')
                name = KNOWN.get(choice.rstrip('+').lower())
                choices.append((name + ('-or-later' if plus and name and not name.endswith('later') else '')
                                if name else 'unknown'))
        if choices:
            out.append(min(choices, key=lambda c: _RANK[kind(c)]))
    return out


# A licence's common name once _plain_name has taken the spelling out of it; only the whole name counts.
PLAIN_NAMES = {'mit': 'MIT', 'apache 2': 'Apache-2.0', 'apache software 2': 'Apache-2.0', 'bsd 3 clause': 'BSD-3-Clause',
               'bsd 2 clause': 'BSD-2-Clause', 'isc': 'ISC', 'unlicense': 'Unlicense', 'mpl 2': 'MPL-2.0',
               'mozilla public 2': 'MPL-2.0',
               **{name % n: 'GPL-%s.0' % n for n in '23' for name in ('gpl %s', 'gnu gpl %s', 'gnu general public %s')},
               **{name: 'AGPL-3.0' for name in ('agpl 3', 'gnu agpl 3', 'gnu affero general public 3', 'affero general public 3')},
               **{name % n: 'LGPL-' + v for n, v in (('3', '3.0'), ('2.1', '2.1'))
                  for name in ('lgpl %s', 'gnu lgpl %s', 'gnu lesser general public %s')}}


def _plain_name(text):
    """'GNU General Public License v3.0 or later' -> ('gnu general public 3', '-or-later')."""
    text = re.sub(r'\s+', ' ', re.sub(r'[,-]', ' ', text.lower().replace('licence', 'license'))).strip()
    text, later = re.subn(r'\+$| or (?:any )?later(?: version)?$', '', text)
    text = re.sub(r'(?:\b|(?<=gpl))v(?:ersion|\.)? ?(?=\d)|(?<=gpl)(?=\d)', ' ', text)     # version 3, v3, v. 3, gplv3, gpl3
    text = re.sub(r'\b(\d)\.0\b', r'\1', re.sub(r'^the | only$|\blicense\b', ' ', text))
    return ' '.join(text.split()), '-or-later' if later else ''


# A licence field that holds a file's name instead of a licence: Comfy's own template writes license = "LICENSE", npm's
# words are "SEE LICENSE IN <file>".
FILE_FIELD = re.compile(r'(?:see (?:the )?licen[cs]e in |see (?:the )?|file: ?)?(?:\./)?([\w./-]+?)(?: file)?', re.I)
USUAL_FILE = re.compile(r'(?:licen[cs]e|copying)(?:\.(?:txt|md|rst))?', re.I)


def _names_licence_file(text, read):
    """Whether a licence field names a licence file that is there and was read (its own row says what it is). read: the
    names (lower case) of the licence files in the field's folder and in the project's top folder."""
    match = FILE_FIELD.fullmatch(text)
    name = match.group(1).lower() if match else ''
    return bool(read) and (name in read or USUAL_FILE.fullmatch(name) is not None)


def _metadata_licence(value, read=()):
    """SPDX ids for a free-text licence field (pyproject, setup.cfg, package.json); read: see _names_licence_file."""
    text = (value or '').strip()
    if not text or _names_licence_file(text, read):
        return []
    if len(text) > 200:
        return [fingerprint(text)]
    alias = ALIASES.get(text.lower())
    if alias:
        return [alias]
    found = spdx_expression(text)
    if found and 'unknown' not in found:
        return found
    name, later = _plain_name(text)
    if name in PLAIN_NAMES:
        spdx = PLAIN_NAMES[name]
        return [spdx + (later if 'GPL' in spdx else '')]
    return [fingerprint(text)]
