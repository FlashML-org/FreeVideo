"""Share codes and links for plugins.

A share code is for places where a link cannot be posted (or is stripped): someone pastes it, alone or inside a whole
post, into the plugins page search box or the global search, and FreeVideo opens that plugin.

    FV-7KM2-QXD        shown and copied like this
    fv 7km2qxd         read the same: case, spaces, dashes and dots do not matter, the FV is optional

- 7 symbols from 30 that cannot be confused (2-9 and A-Z without I, L, O, U; so no 0/O or 1/l/I to mix up), the last a
  check symbol: any one symbol typed wrong is caught, so a mistyped code finds nothing instead of another plugin.
- 6 symbols carry the code (30**6, about 729 million). A code is assigned once, at a plugin's first registration, and
  stored in its index entry; it never changes, even when the plugin is renamed. The registry keeps codes unique.
- The link is the plugin's page on the community site, by id: https://<site>/p/<owner>/<name>. Pasting a link works like a code.
"""
from __future__ import annotations

import hashlib
import re

ALPHABET = '23456789ABCDEFGHJKMNPQRSTVWXYZ'
VALUE = {c: i for i, c in enumerate(ALPHABET)}
BASE = len(ALPHABET)  # 30
WEIGHTS = (7, 11, 13, 17, 19, 23)  # each coprime with 30, so any one wrong symbol changes the check
SITE = 'https://freevideo-community.pages.dev'  # the community site
PREFIX = 'FV'
_SEP = r'[\s\-–—_.·:：]*'
_IN_TEXT = re.compile(r'(?<![0-9A-Z])FV' + _SEP + r'((?:[0-9A-Z]' + _SEP + r'){6}[0-9A-Z])(?![0-9A-Z])')
_ALONE = re.compile(r'[0-9A-Z]{4}' + _SEP + r'[0-9A-Z]{3}')
_LINK = re.compile(r'https?://(?:www\.)?freevideo-community\.pages\.dev/p/'
                   r'([a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,38}/[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,63})(?![a-z0-9-])', re.I)


def _check_symbol(body):
    return ALPHABET[-sum(w * VALUE[c] for w, c in zip(WEIGHTS, body)) % BASE]


def valid(code):
    """Whether a stored code (7 symbols, no FV, no dash) is well formed with a right check symbol."""
    return (isinstance(code, str) and len(code) == 7 and all(c in VALUE for c in code)
            and _check_symbol(code[:6]) == code[6])


def candidate(plugin_id, attempt=0):
    """The code to offer a new plugin: from its id, and from attempt 1, 2, ... when the earlier ones are taken."""
    digest = int.from_bytes(hashlib.sha256(('freevideo-share:%s:%d' % (plugin_id, attempt)).encode()).digest()[:8], 'big')
    body = ''
    for _ in range(6):
        digest, rest = divmod(digest, BASE)
        body += ALPHABET[rest]
    return body + _check_symbol(body)


def assign(plugin_id, taken):
    """A code for a new plugin that is not in taken (codes already in the index)."""
    taken = set(taken)
    for attempt in range(1000):
        code = candidate(plugin_id, attempt)
        if code not in taken:
            return code
    raise ValueError('no free share code')  # 1000 collisions in 729 million: the index would have to be nearly full


def shown(code):
    """FV-7KM2-QXD."""
    return '%s-%s-%s' % (PREFIX, code[:4], code[4:])


def link(plugin_id):
    return '%s/p/%s' % (SITE, plugin_id)


PAGES_UP = False       # whether SITE has the plugins' pages; until then each of their addresses is a page that does not exist


def shared(plugin_id, source):
    """The address to give other people: its page, or while there are none its repository on GitHub (`source`), which FreeVideo installs from too."""
    return link(plugin_id) + '/' if PAGES_UP else source


def _bare(text):
    return re.sub(_SEP, '', text)


def find(text, bare=True):
    """What a pasted text points at: ('code', '7KM2QXD') or ('id', 'ada/film-grain'), or None.

    Looks for a plugin link, then an FV code anywhere in the text (a whole post pasted is fine), then the text alone
    being a 7-symbol code (bare=False: not that; only an FV code or a link counts, for text nobody pasted on purpose, such
    as the clipboard at a first start, where a random 7-character word would match one time in 30). A code whose check
    symbol is wrong is not a code: the search box then searches the words."""
    if not isinstance(text, str) or not text.strip() or len(text) > 5000:
        return None
    match = _LINK.search(text)
    if match:
        return ('id', match.group(1).lower())
    upper = text.upper()
    for match in _IN_TEXT.finditer(upper):
        code = _bare(match.group(1))
        if valid(code):
            return ('code', code)
    if not bare:
        return None
    alone = upper.strip()
    if alone.startswith(PREFIX):
        alone = alone[len(PREFIX):].lstrip(' -–—_.·:：')
    if _ALONE.fullmatch(alone) and valid(_bare(alone)):
        return ('code', _bare(alone))
    return None


def resolve(text, entries):
    """The plugin id a pasted text opens, given the index {id: entry}; None when it names no plugin there."""
    found = find(text)
    if not found:
        return None
    kind, value = found
    if kind == 'id':
        return value if value in entries else None
    return next((plugin_id for plugin_id, entry in entries.items() if entry.get('share_code') == value), None)
