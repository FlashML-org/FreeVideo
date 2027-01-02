"""Plugin registry index, interface v1.

The registry is a folder of JSON files, one per plugin: `<index>/<owner>/<name>.json`. The path is the plugin id, so an id
is unique by construction; display names are checked unique too (case and spaces ignored), so two plugins cannot look
alike on the plugins page. Code stays in the author's repository; an entry records only what a client needs to fetch and
check a version, and our marks on it:

    {"schema": 1, "id": "ada/film-grain", "name": "Film grain", "author": "someone", "repository": "https://github.com/…",
     "owners": [{"id": 1234567, "login": "someone"}], "share_code": "7KM2QXD",
     "sentence": "optional: the sentence it was made from",
     "based_on": {"id": "bob/grain", "version": "1.0.0", "name": "Grain", "author": {"id": 7654321, "login": "other"}},
     "versions": [{"version": "1.2.0", "commit": "<40 hex>", "archive_sha256": "<64 hex>", "archive_bytes": 12345,
                   "api": 1, "requires_freevideo": ">=0.8.3", "published_at": "2026-12-20T00:00:00Z",
                   "permissions": ["network"], "domains": ["api.example.com"],
                   "example": {"video": {"url": "https://…/example.mp4", "sha256": "<64 hex>", "bytes": 1234567},
                               "poster": {"url": "https://…/poster.jpg", "sha256": "<64 hex>", "bytes": 45678}},
                   "deprecated": "optional sentence",
                   "takedown": {"reason": "sentence", "at": "…Z", "by": "<admin login>"}}]}

Rules:
- version is semver (MAJOR.MINOR.PATCH with optional -prerelease); a published version never changes, it can only be
  marked deprecated or taken down (no request does either: the registry stops or removes a whole plugin); versions are listed oldest first and each appears once.
- owners are GitHub accounts by their numeric user id (login kept only to show; a renamed account keeps its id, and
  someone who registers the freed old name gets a new id, so a rename can never hand a plugin over). The first owner is
  the account that registered the plugin; only an owner's request, or a new commit in the plugin's own repository, adds
  a version, and only the owner withdraws the plugin; nothing else in an entry is changed by a request. This is checked against the real account id of who asks
  (plugin_registry_ci.py), not against anything the plugin declares. Takedowns and removing an entry are for the
  registry admins only.
- The author shown anywhere ("Based on X by Y", cards, the author page) is the first owner's GitHub login: verified by
  the registry CI, and `author` is the login it had when it was first listed.
- share_code (plugin_share): assigned at the first registration, unique in the index, never changed.
- sentence: the one sentence the plugin was made from (or the author's one line), shown in quotes under the example.
- i18n: {"<language>": {"name", "sentence"}}: both in other languages, as its newest plugin.json says them; the list shows the
  one of the interface's language. No name in any language may pass as FreeVideo's or be changed without a person looking.
- based_on: the plugin this one was made from ("Make your own version"), with that plugin's name and author as they
  were then, so the line still reads right after the original is renamed or removed. Set once; never changed or
  removed (the registry CI), so credit to the original author cannot be taken away. A plugin taken down cannot be
  built on.
- example: the example video (mp4) and poster image of a version, by https address, sha256 and size
  (video at most 25 MB and 30 s, poster at most 2 MB). The registry takes no example videos: no entry has one.
- highlights: up to 3 short lines (16 Chinese characters or 32 letters each) that the detail page and Discover show under
  the sentence; the README is not shown there.
- withdrawn: {"at": "<UTC time>"}: the author stopped publishing it ("stop sharing"). It leaves
  Discover and cannot be newly installed, but people who installed it keep using it (unlike an admin's removal, which
  stops it); the author can ask for it again, as for a new one. Its id and share code stay its own.
- Counts (installs per mirror, plugins made from it) are not in the entries: they go to
  stats/plugins.json (see check_stats), where no request can change them.
- permissions: what the version may do, from PERMISSIONS (network: goes online; files: reads or writes files outside
  its own folder; commands: runs system commands), sorted, each once; [] = none. Declared by the author
  ([tool.freevideo] permissions, the same in plugin.json); shown before installing, in the same confirmation, and "commands" gets its own line there. It is the author's word, not a limit FreeVideo
  enforces: the confirmation says "the author declares", never "needs no permissions" for [], and
  adds that a plugin can use everything on this computer.
- domains: the hostnames a version goes online to, required and non-empty exactly when permissions has network, and
  absent otherwise: sorted, lowercase, each once, no scheme, port or path, each a full hostname (no "*." wildcard: every
  address written out), at most 32. A public security requirement: the install confirmation shows them, and the registry check compares them with
  the hostnames found in the code.
- packages: the lines of its requirements.txt that name a version (plugin_requirements.versioned), absent when none does: a
  computer compares them with what its engine has, and says on the card that the plugin cannot be used there.
- discover: false: the plugin is left out of the list; its page and its link still work. For FreeVideo's own plugins; the registry
  does not set it on anyone else's.
- requires_freevideo is a comma-joined list of comparators (>=, >, <=, <, ==) on FreeVideo versions; empty = any.
- takedown is remote withdrawal: a client that finds its installed version taken down stops it (plugin_host state
  `takedown`) and shows the reason. It is for FreeVideo's own plugins, whose entries are on main. A plugin of anyone else is stopped whole (stop.json)
  or removed.

`check(folder)` returns every problem in plain words (empty = the index is good). Nothing is signed that check_folder_values,
the same rules on what was read already, finds a problem in.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import plugin_share

SCHEMA = 1
# A plugin id is <owner>/<name>: owner = the publisher's GitHub login at first publication (lower case, at most 39
# characters, no leading, trailing or double hyphen), name = 1 to 64 characters of the same kind.
OWNER = re.compile(r'[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,38}')
NAME = re.compile(r'[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,63}')
ID = re.compile(OWNER.pattern + '/' + NAME.pattern)
ID_TEXT = 'id must be <owner>/<name>: lowercase letters, digits and single dashes (owner at most 39, name at most 64)'
SEMVER = re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)'
                    r'(?:-((?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*))?')
COMPARATOR = re.compile(r'\s*(>=|<=|==|>|<)\s*([0-9]+(?:\.[0-9]+){0,2})\s*')
# A FreeVideo product version (release_notes product_version), not the build number (__version__, a time stamp such as
# 2026.12.19.222437): at most three digits a part, an optional fourth hotfix part and an optional -prerelease.
PRODUCT = re.compile(r'(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})(?:\.[0-9]{1,3})?(?:-[0-9A-Za-z.-]{1,20})?')
HEX40, HEX64 = re.compile(r'[0-9a-f]{40}'), re.compile(r'[0-9a-f]{64}')
STAMP = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z')
LOGIN = re.compile(r'[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,38}')  # GitHub login, lowercased
LOCAL_OWNER = 'local'   # local/<name>: made on this computer, not signed in yet; nobody publishes there
ENTRY_KEYS = {'schema', 'id', 'name', 'author', 'repository', 'owners', 'share_code', 'sentence', 'based_on',
              'withdrawn', 'highlights', 'watch_until', 'discover', 'versions', 'ported_from', 'porter', 'continued_by',
              'folder', 'i18n'}
# i18n: {language: {name?, sentence?}}, its name and its sentence in other languages, as its plugin.json gives them (tongues).
# folder: where the plugin is inside its repository when that repository holds more than one (FreeVideo's own plugins
# are freevideo_engine/official_plugins/<name> of the main repository); a plain relative path.
FOLDER_RE = re.compile(r'(?!.*(?:^|/)\.)[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+){0,7}')   # no part starts with a dot
VERSION_KEYS = {'version', 'commit', 'archive_sha256', 'archive_bytes', 'api', 'requires_freevideo', 'published_at',
                'permissions', 'domains', 'example', 'deprecated', 'takedown', 'hold_until', 'weights_licence', 'weights_reviewed', 'preview',
                'kinds', 'licence', 'notes', 'usage', 'fonts', 'icon', 'packages', 'needs', 'adds', 'holds'}      # needs: the plugins it needs beside it (plugin_needs); adds: what it brings (plugin_adds)
KINDS = ('feature', 'setting', 'model', 'node')   # what a plugin says it adds (plugin_host.KINDS)
MOST_NOTES = 500   # a version's notes: what it adds or changes, shown on the detail page
# A version's usage {text, pictures}: how to use it in the author's words (plugin_usage), plain text with its line
# breaks, and up to USAGE_PICTURES pictures of the repository at that version's commit.
USAGE_TEXT, USAGE_LINES, USAGE_PICTURES = 1000, 40, 3
# The first FreeVideo with plugins: what a plugin runs in when it names none. The two guides name it too;
# one script changes all three (tests/test_plugin_registry).
FIRST_VERSION = '0.9.0'
# A port: the project it was made from, at one commit, under its licence, with its authors.
GITHUB_REPO = re.compile(r'https://github\.com/[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/(?!\.\.?$)[A-Za-z0-9._-]{1,100}')
PREVIEW = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_./-]{0,199}\.(?:png|jpg|jpeg|webp)', re.I)   # the share card's picture
ICON_BYTES = 64 * 1024      # a version's icon: a PNG of its plugin, which the list shows before it is installed (an SVG only once it is)
LICENCE = re.compile(r'[A-Za-z0-9][A-Za-z0-9.+-]{0,63}')   # an SPDX identifier such as MIT, Apache-2.0, GPL-3.0-only
# A version's fonts [{name, licence, source?}]: the ones it brings, for its page (plugin_fonts looks into the files).
# Its source names no user before the host: https://known.site@another/ leads to the other one.
FONTS, FONT_SOURCE = 6, re.compile(r'https://[^\s<>"\'/@\\]{3,253}(?:/[^\s<>"\']{0,300})?')
PERMISSIONS = ('commands', 'files', 'network')


def png_icon(data):
    """Whether these bytes are an icon the list may show: a square PNG of 16 to 512 pixels, at most ICON_BYTES."""
    if not isinstance(data, bytes) or len(data) > ICON_BYTES or data[:8] != b'\x89PNG\r\n\x1a\n' or data[12:16] != b'IHDR' or len(data) < 33:
        return False
    wide, high = int.from_bytes(data[16:20], 'big'), int.from_bytes(data[20:24], 'big')
    return wide == high and 16 <= wide <= 512


def icon_path(value):
    """Whether this names a PNG inside the plugin."""
    return isinstance(value, str) and PREVIEW.fullmatch(value) is not None and value.lower().endswith('.png') and '..' not in value.split('/')


def permissions_problem(value):
    """None when value is a sorted list of distinct PERMISSIONS (possibly empty); else the sentence why not."""
    if not isinstance(value, list) or not all(isinstance(p, str) and p in PERMISSIONS for p in value) \
            or value != sorted(set(value)):
        return 'permissions must list, sorted and each once, any of: %s ([] for none)' % ', '.join(PERMISSIONS)
    return None
DOMAINS_AT_MOST = 32
HOSTNAME = re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')


def domains_problem(value):
    """None when value is a sorted list of 1 to 32 distinct hostnames (lowercase, no scheme, port or path, no wildcard:
    each address written out); else the sentence why not."""
    if not isinstance(value, list) or not 0 < len(value) <= DOMAINS_AT_MOST or not all(
            isinstance(d, str) and len(d) <= 253 and HOSTNAME.fullmatch(d) for d in value) or value != sorted(set(value)):
        return ('domains must list the hostnames the plugin goes online to, sorted and each once, in lowercase with no '
                'https://, port or path, each a full hostname like "api.example.com" (no "*." wildcard: write out each '
                'address); at most %d'
                % DOMAINS_AT_MOST)
    return None


def domain_covers(domains, host):
    """Whether the declared hostnames cover host: the name itself (they are full names, no wildcard)."""
    host = str(host or '').lower().rstrip('.')
    return any(host == d for d in domains or ())


MEDIA = {'video': (('.mp4',), 25_000_000), 'poster': (('.jpg', '.jpeg', '.png', '.webp'), 2_000_000)}


def namespace_account(entries, owner):
    """The account id the namespace <owner> belongs to: the first owner of its earliest entry (None when unused)."""
    found = []
    for plugin_id, entry in entries.items():
        if not isinstance(entry, dict) or plugin_id.split('/')[0] != owner:
            continue
        ids = owner_ids(entry) if not removed(entry) else [entry.get('owner')]
        times = [row.get('published_at') for row in entry.get('versions') or [] if isinstance(row, dict)]
        times = [t for t in times if isinstance(t, str)]
        if ids:
            found.append((min(times) if times else '9999', plugin_id, ids[0]))
    return min(found)[2] if found else None


def folder_name(plugin_id):
    """The on-disk and release-tag form of an id: `<owner>__<name>` (neither part can contain an underscore)."""
    if not isinstance(plugin_id, str) or not ID.fullmatch(plugin_id):
        raise ValueError('not a plugin id: %r' % (plugin_id,))
    return plugin_id.replace('/', '__')


def id_from_folder(name):
    """The plugin id for a folder named `<owner>__<name>`, or None when the name is not that shape."""
    if not isinstance(name, str) or name.count('__') != 1:
        return None
    plugin_id = name.replace('__', '/')
    return plugin_id if ID.fullmatch(plugin_id) else None


def semver(text):
    """(major, minor, patch, prerelease parts) sortable by semver precedence, or None."""
    match = SEMVER.fullmatch(text) if isinstance(text, str) else None
    if not match:
        return None
    pre = match.group(4)
    # A release sorts after its prereleases; numeric identifiers sort before alphanumeric ones.
    parts = tuple((0, int(p), '') if p.isdigit() else (1, 0, p) for p in pre.split('.')) if pre else None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)), (0, parts) if parts else (1, ()))


def _release(text):
    numbers = [int(x) for x in text.split('.')]
    return tuple(numbers + [0] * (3 - len(numbers)))


def parse_range(text):
    """[(operator, (major, minor, patch))], or None when the text is not a range. Empty text = any version."""
    if text is None or text == '':
        return []
    if not isinstance(text, str) or len(text) > 100:
        return None
    out = []
    for part in text.split(','):
        match = COMPARATOR.fullmatch(part)
        if not match:
            return None
        out.append((match.group(1), _release(match.group(2))))
    return out


def product(freevideo_version):
    """(major, minor, patch) of a FreeVideo product version; raises ValueError for anything else.

    A hotfix 0.8.2.1 compares as 0.8.2 and a prerelease 0.8.2-rc1 as 0.8.2 (someone testing a release candidate gets the
    plugins of that release). A build number (the engine's __version__, 2026.12.19.222437) is refused loudly: compared
    as a version it would make every plugin look incompatible without a word."""
    if not isinstance(freevideo_version, str) or not PRODUCT.fullmatch(freevideo_version):
        raise ValueError('%r is not a FreeVideo product version like 0.8.2: pass release_notes product_version '
                         '(launcher_issue.product_version()), not the build number' % (freevideo_version,))
    return _release('.'.join(freevideo_version.split('-', 1)[0].split('.')[:3]))


def current_product_version():
    """This FreeVideo's product version (release_notes.json), or ValueError when the installation does not say."""
    from .launcher_issue import product_version
    value = product_version(None)
    product(value)
    return value


def in_range(freevideo_version, text):
    """Whether the FreeVideo product version satisfies requires_freevideo (False for an unreadable range).
    freevideo_version must be a product version (see product); a build number raises ValueError."""
    have = product(freevideo_version)
    ranges = parse_range(text)
    if ranges is None:
        return False
    tests = {'>=': have.__ge__, '>': have.__gt__, '<=': have.__le__, '<': have.__lt__, '==': have.__eq__}
    return all(tests[op](bound) for op, bound in ranges)


def _https(value):
    return isinstance(value, str) and len(value) <= 500 and re.fullmatch(r'https://[^\s@/]+(/[^\s@]*)?', value) is not None


def _name_key(name):
    import unicodedata
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', name)).casefold()


# Letters from other scripts that look like Latin ones, and digits that pass for letters: folded before names are
# compared, so 'Subtіtles' (Cyrillic і) or 'FreeVide0' is seen as what it pretends to be.
CONFUSABLE = str.maketrans({
    'а': 'a', 'е': 'e', 'о': 'o', 'р': 'p', 'с': 'c', 'у': 'y', 'х': 'x', 'і': 'i', 'ј': 'j', 'ѕ': 's', 'ԁ': 'd',
    'һ': 'h', 'ӏ': 'l', 'к': 'k', 'м': 'm', 'т': 't', 'в': 'b', 'н': 'h', 'ԛ': 'q', 'ԝ': 'w', 'ɡ': 'g', 'ı': 'i',
    'α': 'a', 'ο': 'o', 'ρ': 'p', 'ν': 'v', 'ι': 'i', 'κ': 'k', 'τ': 't', 'υ': 'u', 'χ': 'x', 'ε': 'e', 'β': 'b',
    'μ': 'u', 'η': 'n', 'ω': 'w', '0': 'o', '1': 'l', '3': 'e', '5': 's', '|': 'l'})
# Words only FreeVideo's own owners (OFFICIAL_OWNERS) may use in an owner or a plugin name.
RESERVED_WORDS = ('官方', 'freevideo', 'flashml', 'official')
# First words of FreeVideo's own addresses under /freevideo/plugins/, where a plugin's id stands too: an owner with one of
# them would have its plugin answer, or be asked, in the place of FreeVideo's own route.
ROUTE_WORDS = frozenset(('about', 'catalog', 'files', 'find', 'github', 'install', 'jobs', 'making', 'mine', 'nodes', 'page-key',
                         'publishing', 'restart', 'restart-state'))


def name_skeleton(text):
    """What a name looks like: NFKC, case folded, look-alike letters folded, i and l made one, only letters kept."""
    import unicodedata
    text = unicodedata.normalize('NFKC', str(text)).casefold().translate(CONFUSABLE)
    text = ''.join(c for c in unicodedata.normalize('NFKD', text) if not unicodedata.combining(c))
    return re.sub(r'[\W\d_]+', '', text).replace('rn', 'm').replace('i', 'l')


def impersonation(plugin_id, name):
    """A sentence when a plugin that is not FreeVideo's own uses FreeVideo's words in its owner or name, else None."""
    owner = str(plugin_id or '').split('/', 1)[0]
    if owner in OFFICIAL_OWNERS:
        return None
    for word in RESERVED_WORDS:
        key = name_skeleton(word) or word
        if key in name_skeleton(owner) or key in name_skeleton(name or '') or word in str(name or '').casefold():
            return '%s is a word only FreeVideo\'s own plugins use (owner or name)' % word
    return None


def looks_like(name, names):
    """The names in `names` that look the same as `name` once look-alike letters are folded (not the same name)."""
    skeleton = name_skeleton(name)
    return sorted(other for other in names if other != name and skeleton and name_skeleton(other) == skeleton)


def account_id(value):
    """A GitHub numeric user id (positive whole number), or None."""
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 < value < 10 ** 12 else None


def _account(value):
    return (isinstance(value, dict) and set(value) == {'id', 'login'} and account_id(value['id']) is not None
            and isinstance(value['login'], str) and LOGIN.fullmatch(value['login']) is not None)


# Characters that change how text is shown without showing themselves: direction overrides and isolates (a name like
# 'evil\u202egnp.exe' reads as 'evilexe.png'), zero-width spaces and joiners, marks and the byte-order mark.
HIDDEN = frozenset(range(0x202a, 0x202f)) | frozenset(range(0x2066, 0x206a)) | frozenset(range(0x200b, 0x2010)) \
    | {0x061c, 0x2060, 0xfeff}


def _plain(value):
    """Text with no control characters and nothing that hides itself or turns the text around."""
    return isinstance(value, str) and not any(ord(c) < 32 or 0x7f <= ord(c) < 0xa0 or ord(c) in HIDDEN for c in value)


def finding(value):
    """What a check found, as it travels from the registry to the author's page: {code, file?, line?, package?, most?, size?,
    why?, licence?, own?} (the last three of a font, plugin_fonts.told; `why` also of not_accepted: which detail), each of its form; None for anything else. No sentence, and nothing of what a file says."""
    if not isinstance(value, dict) or not isinstance(value.get('code'), str) or not re.fullmatch(r'[a-z0-9_]{1,40}', value['code']):
        return None
    kept = dict(code=value['code'])
    if isinstance(value.get('file'), str) and value['file']:
        kept['file'] = plain_text(value['file'])[:200]
    for key in ('line', 'most', 'size'):
        if type(value.get(key)) is int and 0 < value[key] < 10 ** 9:
            kept[key] = value[key]
    if isinstance(value.get('package'), str) and re.fullmatch(r'[a-z0-9][a-z0-9-]{0,99}', value['package']):
        kept['package'] = value['package']
    for key, form in (('why', re.compile('[a-z_]{1,40}')), ('licence', LICENCE), ('own', LICENCE)):
        if isinstance(value.get(key), str) and form.fullmatch(value[key]):
            kept[key] = value[key]
    return kept


def plain_text(value):
    """value with control characters and self-hiding characters (HIDDEN) taken out; tabs and line breaks become spaces."""
    return ''.join(' ' if c in '\t\n\r' else c for c in str(value)
                   if c in '\t\n\r' or not (ord(c) < 32 or 0x7f <= ord(c) < 0xa0 or ord(c) in HIDDEN))


# FreeVideo's interface languages (web/locales; tests keep the two the same). An i18n key outside them and ALSO is left out.
LOCALES = ('de', 'en', 'es', 'fr', 'id', 'it', 'pl', 'pt-BR', 'ru', 'tr', 'uk', 'zh-Hans', 'zh-Hant')
# What their authors write for some of them; the page's own key wins when both are there.
ALSO = {'zh': 'zh-Hans', 'zh-CN': 'zh-Hans', 'zh-SG': 'zh-Hans', 'zh-TW': 'zh-Hant', 'zh-HK': 'zh-Hant', 'pt': 'pt-BR'}


def tongues(value, plugin_id=None):
    """{locale: {name?, description?, usage?}} from the manifest's optional `i18n` (the page shows its language's,
    then zh-Hans for zh-Hant, then the top-level name and description, which stay required); anything else is left out, and so
    is a name that passes as FreeVideo's in one language alone (`plugin_id`: whose words these are; None for FreeVideo's own)."""
    out = {}
    if not isinstance(value, dict):
        return out
    for locale, words in sorted(value.items(), key=lambda item: item[0] in ALSO):
        locale = ALSO.get(locale, locale)
        if locale not in LOCALES or locale in out or not isinstance(words, dict):
            continue
        row = {key: text[:limit] for key, limit in (('name', 80), ('description', 300))
               if isinstance(words.get(key), str) and (text := plain_text(words[key]).strip())}
        if plugin_id and impersonation(plugin_id, row.get('name')):
            del row['name']
        usage = usage_text(words.get('usage'))
        if usage:
            row['usage'] = usage
        if row:
            out[locale] = row
    return out


def directory_words(value, plugin_id=None):
    """A manifest's i18n as an entry keeps it: {language: {name?, sentence?}}, {} for none."""
    rows = {tag: {**({'name': row['name']} if row.get('name') else {}), **({'sentence': row['description'][:200].strip()} if row.get('description') else {})}
            for tag, row in tongues(value, plugin_id).items()}
    return {tag: rows[tag] for tag in sorted(rows) if rows[tag]}


TONGUE = re.compile(r'[a-z]{2,3}(?:-[A-Z][A-Za-z]{1,3})?')      # one this FreeVideo does not speak may be there: made for a later one


def directory_words_problem(plugin_id, value):
    """None when value is an entry's i18n; else the sentence why not."""
    if not isinstance(value, dict) or not 0 < len(value) <= 40 or not all(
            isinstance(tag, str) and TONGUE.fullmatch(tag) and isinstance(row, dict) and row and set(row) <= {'name', 'sentence'}
            and ('name' not in row or _sentence(row['name'], 80)) and ('sentence' not in row or _sentence(row['sentence'])) for tag, row in value.items()):
        return 'i18n must be {"<language>": {"name": "<1 to 80 characters>", "sentence": "<one line of at most 200 characters>"}}'
    return next(filter(None, (impersonation(plugin_id, row.get('name')) for row in value.values())), None)


def names_of(entry):
    """Every name an entry goes by: its own, and those in other languages. The entry may be one nobody checked yet."""
    words = entry.get('i18n') if isinstance(entry.get('i18n'), dict) else {}
    return [name for name in (entry.get('name'), *(row.get('name') for _, row in sorted(words.items()) if isinstance(row, dict))) if isinstance(name, str) and name.strip()]


def same_or_like(name, names):
    """The names in `names` that are the same as `name` but for case and spaces, or look the same (looks_like)."""
    return sorted({other for other in names if _name_key(other) == _name_key(name)} | set(looks_like(name, names)))


def usage_text(value):
    """value as a usage's text: plain_text of each line, at most one empty line in a row, USAGE_LINES lines and USAGE_TEXT
    characters; '' for none."""
    if not isinstance(value, str):
        return ''
    lines = [plain_text(line).rstrip() for line in re.split(r'\r\n|[\n\r\u2028\u2029]', value)]
    lines = [line for index, line in enumerate(lines) if line or (index and lines[index - 1])]
    return '\n'.join('\n'.join(lines).strip().split('\n')[:USAGE_LINES])[:USAGE_TEXT].rstrip()


def fonts_problem(value):
    """None when value lists a version's fonts, [{name, licence, source?}]; else the sentence why not."""
    if isinstance(value, list) and 0 < len(value) <= FONTS and all(
            isinstance(row, dict) and {'name', 'licence'} <= set(row) <= {'name', 'licence', 'source'}
            and _plain(row['name']) and row['name'].strip() == row['name'] and 0 < len(row['name']) <= 80
            and isinstance(row['licence'], str) and LICENCE.fullmatch(row['licence'])
            and ('source' not in row or _plain(row['source']) and FONT_SOURCE.fullmatch(row['source'])) for row in value):
        return None
    return 'fonts must list up to %d fonts, each {"name", "licence", "source"} (source an https:// address, optional)' % FONTS


def usage_problem(value):
    """None when value is a usage {text, pictures?} as the detail page shows it; else the sentence why not."""
    if not isinstance(value, dict) or not {'text'} <= set(value) <= {'text', 'pictures'}:
        return 'usage must be {"text": "how to use it", "pictures": ["usage/step.png"]} (pictures optional)'
    if not isinstance(value['text'], str) or not value['text'].strip() or usage_text(value['text']) != value['text']:
        return ('usage.text must be plain text of at most %d characters and %d lines, with no hidden characters and no empty '
                'lines at its ends' % (USAGE_TEXT, USAGE_LINES))
    pictures = value.get('pictures', [])
    if not isinstance(pictures, list) or len(pictures) > USAGE_PICTURES or not all(
            isinstance(p, str) and PREVIEW.fullmatch(p) and '..' not in p.split('/') for p in pictures) or len(set(pictures)) != len(pictures):
        return 'usage.pictures must list up to %d pictures in the plugin, each once, like usage/step.png' % USAGE_PICTURES
    return None


def _sentence(value, limit=200):
    return _plain(value) and 0 < len(value.strip()) <= limit


HIGHLIGHTS = 3
HIGHLIGHT_WIDTH = 32  # 16 Chinese characters or 32 letters (wide characters count twice)


def width(text):
    import unicodedata
    return sum(2 if unicodedata.east_asian_width(c) in ('W', 'F') else 1 for c in text)


def highlights_problem(value):
    if not isinstance(value, list) or not 1 <= len(value) <= HIGHLIGHTS or not all(
            _sentence(v, 64) and width(v.strip()) <= HIGHLIGHT_WIDTH and v == v.strip() for v in value):
        return 'highlights must be 1 to %d short lines (16 Chinese characters or 32 letters each)' % HIGHLIGHTS
    return None


def highlights_that_fit(value):
    """Those of `value` the page has room for: one that is too long is left out, and the plugin is listed without it."""
    return [v for v in value if highlights_problem([v]) is None][:HIGHLIGHTS]


def _example_problems(example):
    if not isinstance(example, dict) or 'video' not in example or set(example) - set(MEDIA):
        return ['example must have a video and may have a poster']
    problems = []
    for kind, media in example.items():
        endings, limit = MEDIA[kind]
        if not (isinstance(media, dict) and set(media) == {'url', 'sha256', 'bytes'} and _https(media['url'])
                and media['url'].lower().split('?')[0].endswith(endings)
                and isinstance(media['sha256'], str) and HEX64.fullmatch(media['sha256'])
                and isinstance(media['bytes'], int) and not isinstance(media['bytes'], bool)
                and 0 < media['bytes'] <= limit):
            problems.append('example %s needs an https url ending in %s, its sha256 and its bytes (at most %d MB)'
                            % (kind, ' or '.join(endings), limit // 1_000_000))
    return problems


# The account shown as the author of everything in FreeVideo's own namespace: the admin who listed it
# is a person; the plugin is FreeVideo's.
OFFICIAL_ACCOUNT = {'id': 286493426, 'login': 'FlashML-org'}


def author(entry):
    """{"id", "login"} of the author shown for an entry: its first owner, or FreeVideo's account in its own namespace."""
    if str(entry.get('id') or '').split('/', 1)[0] in OFFICIAL_OWNERS:
        return dict(OFFICIAL_ACCOUNT)
    return dict(entry['owners'][0])


# GitHub's static picture of an account, by its numeric id: no API call, nothing the author supplies.
AVATAR = 'https://avatars.githubusercontent.com/u/%d?v=4'
AVATAR_RE = re.compile(r'https://avatars\.githubusercontent\.com/u/[1-9][0-9]{0,11}\?v=4')


def avatar(entry):
    return AVATAR % author(entry)['id']


def owner_ids(entry):
    return [o['id'] for o in entry.get('owners') or [] if isinstance(o, dict) and account_id(o.get('id'))]


# owner: the first owner's account id, kept so the namespace stays with that account.
REMOVED_KEYS = {'schema', 'id', 'share_code', 'owner', 'removed'}


def removed(entry):
    """Whether an entry is the mark a removed plugin leaves: {schema, id, share_code, owner, removed: {reason, at, by}}.
    An entry is never deleted: its id and share code stay taken, so an old link or code can never open
    another plugin; it says the plugin was removed, and why."""
    return isinstance(entry, dict) and 'removed' in entry


# Written by the registry only (plugin_request.py; the judge refuses them from anyone else):
# - watch_until (entry): an author's first plugin, or a new one declaring commands or network, opens by its link at once
#   and is left out of the list for its first two days;
# - hold_until (version): installed copies take an update after 48 hours, or 24 once a person approved it, so an admin
#   can take it down before anyone has it.
def _before(stamp, now):
    import time
    return isinstance(stamp, str) and STAMP.fullmatch(stamp) and \
        (time.time() if now is None else (_seconds(now) if isinstance(now, str) else now)) < _seconds(stamp)


def listed(entries, now=None):
    """{id: entry} that Discover, the summary and the rankings show: not removed, not withdrawn by its author, not still
    under watch, and without `discover: false` (shown in search but not in Discover or rankings; registry admins only)."""
    return {i: e for i, e in live(entries).items()
            if 'withdrawn' not in e and 'discover' not in e and not _before(e.get('watch_until'), now)}


def live(entries):
    """{id: entry} without removed plugins: what pages list and what can be installed or built on."""
    return {i: e for i, e in entries.items() if not removed(e)}


def _down_problems(down, what):
    if not (isinstance(down, dict) and set(down) == {'reason', 'at', 'by'}
            and _sentence(down['reason'])
            and isinstance(down['at'], str) and STAMP.fullmatch(down['at'])
            and isinstance(down['by'], str) and down['by'].strip()):
        return ['%s needs reason (one sentence), at (UTC time) and by' % what]
    if re.search(r'[a-z][a-z0-9+.-]*://|www\.', down['reason'], re.I) or '\n' in down['reason']:
        return ['%s reason must be one plain sentence with no address in it' % what]
    return []


def port_problems(value):
    """ported_from {repository, repository_id, owner_id, commit, licence, authors}, porter {id, login} and continued_by
    (an id): a port names the project it came from and who ported it; the original author may later carry it on under
    another id. repository_id and owner_id are GitHub's numbers for the original repository and its owner when it was
    ported: names can be given up and taken by someone else, numbers are never reused, so a claim goes by them."""
    problems = []
    if 'ported_from' in value:
        port = value['ported_from']
        if not (isinstance(port, dict) and set(port) == {'repository', 'repository_id', 'owner_id', 'commit', 'licence', 'authors'}
                and all(type(port[k]) is int and 0 < port[k] < 1 << 53 for k in ('repository_id', 'owner_id'))
                and isinstance(port['repository'], str) and GITHUB_REPO.fullmatch(port['repository'])
                and isinstance(port['commit'], str) and HEX40.fullmatch(port['commit'])
                and isinstance(port['licence'], str) and LICENCE.fullmatch(port['licence'])
                and isinstance(port['authors'], list) and 0 < len(port['authors']) <= 10
                and all(isinstance(a, str) and LOGIN.fullmatch(a) for a in port['authors'])
                and len(set(port['authors'])) == len(port['authors'])):
            problems.append('ported_from needs repository (https://github.com/<owner>/<repo>), repository_id and owner_id '
                            '(GitHub\'s numbers for the repository and its owner), commit (40 characters), '
                            'licence (an SPDX identifier) and authors (1 to 10 GitHub logins, lowercase)')
        if not _account(value.get('porter')):
            problems.append('a port names its porter {"id", "login"}')
    elif 'porter' in value:
        problems.append('porter belongs only to a port (an entry with ported_from)')
    if 'continued_by' in value:
        if not isinstance(value['continued_by'], str) or not ID.fullmatch(value['continued_by']):
            problems.append('continued_by must be the id of the plugin that carries this one on')
        elif value['continued_by'] == value.get('id'):
            problems.append('continued_by cannot name the plugin itself')
    return problems


def weights_licence_problem(value):
    """None when value is {"name": <the model weights' licence, 1-80 characters>, "restricted": true|false}: restricted
    marks weights for non-commercial or research use only (shown as such)."""
    if isinstance(value, dict) and set(value) == {'name', 'restricted'} and _sentence(value['name'], 80) \
            and isinstance(value['restricted'], bool):
        return None
    return 'weights_licence must be {"name": "<licence of the model weights>", "restricted": true or false}'


def check_entry(value, file_id=None):
    """Problems of one entry, in plain words."""
    if not isinstance(value, dict):
        return ['the file is not a JSON object']
    if removed(value):
        problems = [] if set(value) == REMOVED_KEYS else [
            'a removed plugin keeps only schema, id, share_code, owner (its first owner\'s account id) and removed']
        if not account_id(value.get('owner')):
            problems.append('owner must be the account id of the plugin\'s first owner')
        if value.get('schema') != SCHEMA:
            problems.append('schema must be %d' % SCHEMA)
        if not isinstance(value.get('id'), str) or not ID.fullmatch(value['id']):
            problems.append(ID_TEXT)
        elif file_id is not None and value['id'] != file_id:
            problems.append('id %s does not match the file name %s.json' % (value['id'], file_id))
        if not plugin_share.valid(value.get('share_code')):
            problems.append('share_code must be 7 symbols from %s with a right check symbol' % plugin_share.ALPHABET)
        return problems + _down_problems(value.get('removed'), 'removed')
    problems = []
    extra = set(value) - ENTRY_KEYS
    if extra:
        problems.append('unknown fields: %s' % ', '.join(sorted(extra)))
    if value.get('schema') != SCHEMA:
        problems.append('schema must be %d' % SCHEMA)
    plugin_id = value.get('id')
    if not isinstance(plugin_id, str) or not ID.fullmatch(plugin_id):
        problems.append(ID_TEXT)
    elif file_id is not None and plugin_id != file_id:
        problems.append('id %s does not match the file name %s.json' % (plugin_id, file_id))
    elif plugin_id.split('/')[0] == LOCAL_OWNER:
        problems.append('%s/ is for plugins made before signing in; a published one is under its author\'s login' % LOCAL_OWNER)
    elif plugin_id.split('/')[0] in ROUTE_WORDS:
        problems.append('%s/ is one of FreeVideo\'s own addresses, so it cannot be an owner' % plugin_id.split('/')[0])
    for key, limit in (('name', 80), ('author', 80)):
        if not _sentence(value.get(key), limit):
            problems.append('%s must be plain text of 1 to %d characters' % (key, limit))
    if not _https(value.get('repository')):
        problems.append('repository must be an https address')
    if 'folder' in value and not (isinstance(value['folder'], str) and len(value['folder']) <= 200
                                  and FOLDER_RE.fullmatch(value['folder'])):
        problems.append('folder must be a plain path inside the repository, like plugins/film-grain')
    owners = value.get('owners')
    if (not isinstance(owners, list) or not 0 < len(owners) <= 20 or not all(
            isinstance(o, dict) and set(o) == {'id', 'login'} and account_id(o['id']) and isinstance(o['login'], str)
            and LOGIN.fullmatch(o['login']) for o in owners) or len({o['id'] for o in owners}) != len(owners)):
        problems.append('owners must list 1 to 20 different GitHub accounts as {"id": <user id>, "login": "<login>"}')
    if not plugin_share.valid(value.get('share_code')):
        problems.append('share_code must be 7 symbols from %s with a right check symbol' % plugin_share.ALPHABET)
    if 'withdrawn' in value and not (isinstance(value['withdrawn'], dict) and set(value['withdrawn']) == {'at'}
                                     and isinstance(value['withdrawn']['at'], str) and STAMP.fullmatch(value['withdrawn']['at'])):
        problems.append('withdrawn must be {"at": "<UTC time>"}')
    if 'watch_until' in value and not (isinstance(value['watch_until'], str) and STAMP.fullmatch(value['watch_until'])):
        problems.append('watch_until must be a UTC time')
    if 'discover' in value and value['discover'] is not False:
        problems.append('discover can only be false')
    if 'highlights' in value and highlights_problem(value['highlights']):
        problems.append(highlights_problem(value['highlights']))
    if isinstance(value.get('id'), str) and isinstance(value.get('name'), str) and impersonation(value['id'], value['name']):
        problems.append(impersonation(value['id'], value['name']))
    if 'sentence' in value and not _sentence(value['sentence']):
        problems.append('sentence must be one line of at most 200 characters')
    if 'i18n' in value and directory_words_problem(plugin_id, value['i18n']):
        problems.append(directory_words_problem(plugin_id, value['i18n']))
    if 'based_on' in value:
        base = value['based_on']
        if not (isinstance(base, dict) and set(base) == {'id', 'version', 'name', 'author'}
                and isinstance(base['id'], str) and ID.fullmatch(base['id']) and semver(base['version']) is not None
                and _sentence(base['name'], 80) and _account(base['author'])):
            problems.append('based_on needs the original plugin\'s id, version, name and author {"id", "login"}')
        elif base['id'] == plugin_id:
            problems.append('based_on cannot name the plugin itself')
    problems += port_problems(value)
    versions = value.get('versions')
    if not isinstance(versions, list) or not versions:
        return problems + ['versions must list at least one version']
    seen = []
    for index, row in enumerate(versions):
        where = 'version %d' % (index + 1)
        if not isinstance(row, dict):
            problems.append('%s is not an object' % where)
            continue
        extra = set(row) - VERSION_KEYS
        if extra:
            problems.append('%s: unknown fields: %s' % (where, ', '.join(sorted(extra))))
        key = semver(row.get('version'))
        if key is None:
            problems.append('%s: version must be semver, like 1.2.0' % where)
        else:
            where = 'version %s' % row['version']
            if seen and key <= seen[-1]:
                problems.append('%s: versions must be listed oldest first, each once' % where)
            seen.append(key)
        if not isinstance(row.get('commit'), str) or not HEX40.fullmatch(row['commit']):
            problems.append('%s: commit must be a full 40-character git commit' % where)
        if not isinstance(row.get('archive_sha256'), str) or not HEX64.fullmatch(row['archive_sha256']):
            problems.append('%s: archive_sha256 must be 64 lowercase hex characters' % where)
        if not isinstance(row.get('archive_bytes'), int) or isinstance(row['archive_bytes'], bool) or row['archive_bytes'] <= 0:
            problems.append('%s: archive_bytes must be a positive whole number' % where)
        if type(row.get('api')) is not int or row['api'] not in (1, 2):
            problems.append('%s: api must be 1 or 2' % where)
        if parse_range(row.get('requires_freevideo')) is None:
            problems.append('%s: requires_freevideo must look like ">=%s"' % (where, FIRST_VERSION))
        if not isinstance(row.get('published_at'), str) or not STAMP.fullmatch(row['published_at']):
            problems.append('%s: published_at must be a UTC time like 2026-12-20T00:00:00Z' % where)
        found = permissions_problem(row.get('permissions'))
        if found:
            problems.append('%s: %s' % (where, found))
        if not isinstance(row.get('permissions'), list) or 'network' not in row['permissions']:
            if 'domains' in row:
                problems.append('%s: domains belong only to a version that declares the network permission' % where)
        elif domains_problem(row.get('domains')):
            problems.append('%s: %s' % (where, domains_problem(row.get('domains'))))
        if 'example' in row:
            problems += ['%s: %s' % (where, p) for p in _example_problems(row['example'])]
        if 'icon' in row and not icon_path(row['icon']):
            problems.append('%s: icon must be a PNG of the plugin, like icon.png' % where)
        if 'preview' in row and not (isinstance(row['preview'], str) and PREVIEW.fullmatch(row['preview'])
                                     and '..' not in row['preview'].split('/')):
            problems.append('%s: preview must be a picture in the repository, like docs/preview.png' % where)
        if 'kinds' in row and not (isinstance(row['kinds'], list) and row['kinds'] and len(set(row['kinds'])) == len(row['kinds'])
                                   and all(k in KINDS for k in row['kinds'])):
            problems.append('%s: kinds must name one or more of %s' % (where, ', '.join(KINDS)))
        if 'notes' in row and not _sentence(row['notes'], MOST_NOTES):
            problems.append('%s: notes must be plain text of at most %d characters (what this version adds or changes)'
                            % (where, MOST_NOTES))
        if 'usage' in row and usage_problem(row['usage']):
            problems.append('%s: %s' % (where, usage_problem(row['usage'])))
        if 'fonts' in row and fonts_problem(row['fonts']):
            problems.append('%s: %s' % (where, fonts_problem(row['fonts'])))
        if 'needs' in row and needs_problem(row['needs'], plugin_id):
            problems.append('%s: %s' % (where, needs_problem(row['needs'], plugin_id)))
        if 'adds' in row:
            from . import plugin_adds
            if plugin_adds.problem_of(row['adds']):
                problems.append('%s: %s' % (where, plugin_adds.problem_of(row['adds'])))
        if 'holds' in row:
            from . import plugin_adds
            if plugin_adds.holds_problem(row['holds'], row.get('adds')):
                problems.append('%s: %s' % (where, plugin_adds.holds_problem(row['holds'], row.get('adds'))))
        if 'packages' in row and packages_problem(row['packages']):
            problems.append('%s: %s' % (where, packages_problem(row['packages'])))
        if 'licence' in row and not (isinstance(row['licence'], str) and LICENCE.fullmatch(row['licence'])):
            problems.append('%s: licence must be the SPDX identifier of the plugin\'s licence, like MIT' % where)
        if 'weights_licence' in row and weights_licence_problem(row['weights_licence']):
            problems.append('%s: %s' % (where, weights_licence_problem(row['weights_licence'])))
        if 'weights_reviewed' in row and not (isinstance(row['weights_reviewed'], list) and 0 < len(row['weights_reviewed']) <= 64
                                              and all(isinstance(s, str) and HEX64.fullmatch(s) for s in row['weights_reviewed'])):
            problems.append('%s: weights_reviewed must list the SHA-256 of the model files that were reviewed' % where)
        if 'deprecated' in row and not _sentence(row['deprecated']):
            problems.append('%s: deprecated must be one sentence (at most 200 characters)' % where)
        if 'takedown' in row:
            problems += ['%s: %s' % (where, p) for p in _down_problems(row['takedown'], 'takedown')]
        if 'hold_until' in row and not (isinstance(row['hold_until'], str) and STAMP.fullmatch(row['hold_until'])):
            problems.append('%s: hold_until must be a UTC time' % where)
    return problems


_PERSON, _DOWN, _MEDIUM = {'id', 'login'}, {'reason', 'at', 'by'}, {'url', 'sha256', 'bytes'}
_INSIDE = {'based_on': {'id', 'version', 'name', 'author'}, 'porter': _PERSON, 'withdrawn': {'at'}, 'removed': _DOWN,
           'takedown': _DOWN, 'weights_licence': {'name', 'restricted'}, 'usage': {'text', 'pictures'},
           'ported_from': {'repository', 'repository_id', 'owner_id', 'commit', 'licence', 'authors'}}
# What an entry can do without when this FreeVideo cannot read it. Never a mark that holds a plugin back (withdrawn,
# watch_until, discover).
_SPARE = ('sentence', 'i18n', 'highlights', 'based_on', 'ported_from', 'porter', 'continued_by', 'folder')


def _only(value, keys):
    return {k: v for k, v in value.items() if k in keys} if isinstance(value, dict) else value


def _known_fields(value, keys):
    out = {k: _only(v, _INSIDE[k]) if k in _INSIDE else v for k, v in _only(value, keys).items()}
    if isinstance(out.get('based_on'), dict) and 'author' in out['based_on']:
        out['based_on']['author'] = _only(out['based_on']['author'], _PERSON)
    if isinstance(out.get('owners'), list):
        out['owners'] = [_only(o, _PERSON) for o in out['owners']]
    if isinstance(out.get('i18n'), dict):
        out['i18n'] = {tag: _only(words, {'name', 'sentence'}) for tag, words in out['i18n'].items()}
    if isinstance(out.get('fonts'), list):
        out['fonts'] = [_only(font, {'name', 'licence', 'source'}) for font in out['fonts']]
    if isinstance(out.get('example'), dict):
        out['example'] = {k: _only(v, _MEDIUM) for k, v in out['example'].items() if k in MEDIA}
    return out


def readable(values):
    """{id: entry} as this FreeVideo can read signed entries a newer registry may have made: fields it does not know are
    left out, then each entry is checked as always. A version it cannot read (a permission or an interface made later)
    is left out, but one that was taken down stays known as taken down; an entry it cannot read at all is left out
    alone, never the others with it."""
    out = {}
    for plugin_id, value in values.items():
        if not isinstance(value, dict):
            continue
        entry = _known_fields(value, REMOVED_KEYS if removed(value) else ENTRY_KEYS)
        if not removed(value) and isinstance(entry.get('versions'), list):
            rows, entry['versions'] = entry['versions'], []
            bare = {k: v for k, v in entry.items() if k not in _SPARE}
            for row in rows:
                row = _known_fields(row, VERSION_KEYS) if isinstance(row, dict) else {}
                if check_entry(dict(bare, versions=[row]), plugin_id):
                    if 'takedown' not in row:
                        continue
                    row = dict({k: row.get(k) for k in ('version', 'commit', 'archive_sha256', 'archive_bytes',
                                                        'published_at', 'takedown')},
                               api=1, permissions=[], requires_freevideo='>=' + FIRST_VERSION)
                    if check_entry(dict(bare, versions=[row]), plugin_id):
                        continue
                entry['versions'].append(row)
            if check_entry(entry, plugin_id):
                entry = dict(bare, versions=entry['versions'])
        if not check_entry(entry, plugin_id):
            out[plugin_id] = entry
    return out


def check_folder_values(values):
    """Problems of an index given as {file id: parsed JSON, or None when unreadable}, in plain words."""
    problems, names, codes = [], {}, {}
    for file_id in sorted(values):
        value, name = values[file_id], '%s.json' % file_id
        if value is None:
            problems.append('%s: not readable JSON' % name)
            continue
        found = check_entry(value, file_id)
        problems += ['%s: %s' % (name, p) for p in found]
        if found:
            continue
        if value['share_code'] in codes:
            problems.append('%s: share_code %s is already used by %s' % (name, value['share_code'], codes[value['share_code']]))
        codes.setdefault(value['share_code'], file_id)
        if removed(value):
            continue  # a removed plugin's name is free again; its id and code are not
        key = _name_key(value['name'])
        if key in names:
            problems.append('%s: name %r is already used by %s' % (name, value['name'], names[key]))
            continue
        names[key] = file_id
    return problems


def read_folder(folder):
    """({id: parsed JSON or None when unreadable} for every index/<owner>/<name>.json, [problem] for every .json file
    anywhere else in the folder)."""
    values, stray = {}, []
    root = Path(folder)
    for path in sorted(root.rglob('*.json')):
        parts = path.relative_to(root).parts
        if path.is_symlink() or path.parent.is_symlink():
            stray.append('%s: an entry is a plain file, not a link' % '/'.join(parts))
            continue
        if len(parts) != 2:
            stray.append('%s: an entry belongs in index/<owner>/<name>.json' % '/'.join(parts))
            continue
        file_id = '%s/%s' % (parts[0], path.stem)
        try:
            values[file_id] = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            values[file_id] = None
    return values, stray


def load(folder):
    """{id: entry} for every <owner>/<name>.json in the index folder; raises ValueError listing every problem."""
    values, stray = read_folder(folder)
    problems = stray + check_folder_values(values)
    if problems:
        raise ValueError(problems)
    return values


def check(folder):
    """Every problem of the index folder in plain words; empty when a client can use it."""
    try:
        load(folder)
    except ValueError as error:
        return list(error.args[0])
    return []


def usable(entry, freevideo_version, now=None):
    """The newest version of an entry this FreeVideo can install: not taken down, not deprecated, in range. Or None.
    freevideo_version is the product version (current_product_version()); a build number raises ValueError."""
    product(freevideo_version)
    if removed(entry) or 'withdrawn' in entry:
        return None
    rows = [row for row in entry['versions'] if 'takedown' not in row and 'deprecated' not in row
            and in_range(freevideo_version, row.get('requires_freevideo')) and not _before(row.get('hold_until'), now)]
    return max(rows, key=lambda row: semver(row['version'])) if rows else None


def takedowns(entries):
    """{id: {version: reason}} for every version taken down, {id: {"*": reason}} for a removed plugin (every version):
    what plugin_host stops as `takedown`."""
    out = {}
    for plugin_id, entry in entries.items():
        if removed(entry):
            # Removed: every version stops, with the reason the plugin was removed.
            out[plugin_id] = {'*': entry['removed']['reason']}
            continue
        for row in entry['versions']:
            if 'takedown' in row:
                out.setdefault(plugin_id, {})[row['version']] = row['takedown']['reason']
    return out


def add_version(entry, row):
    """A copy of entry with row appended; raises ValueError when the version exists (published versions never change)
    or would not be the newest."""
    if any(old['version'] == row['version'] for old in entry['versions']):
        raise ValueError('version %s is already published; publish a new version number instead' % row['version'])
    newest = max(semver(old['version']) for old in entry['versions'])
    if semver(row['version']) <= newest:
        raise ValueError('version %s is not newer than the published ones' % row['version'])
    return dict(entry, versions=[*entry['versions'], row])


# Where clients fetch archives. Clients never read the per-plugin files of the repository: they read the signed, layered list
# (LAYER_ADDRESSES), so a mirror (GitHub, jsDelivr) can only serve what the registry signed.
# The registry packs every version itself (authors never upload one) and keeps it in its own repository: one release per
# plugin tagged <owner>__<name>, with one <version>.zip per version (never replaced) and a ping.txt, which nothing reads.
# ModelScope can hold a second copy. Whichever serves it, an archive counts only when its sha256 is the one in the checked
# entry, so the place it comes from is not trusted.
RELEASES = 'https://github.com/FlashML-org/FreeVideo-plugins/releases/download/{folder}/'
ARCHIVE_ADDRESSES = (RELEASES + '{version}.zip',
                     'https://modelscope.cn/models/BowenXue/FreeVideo-plugins/resolve/master/archives/{owner}/{name}/{version}.zip')
PING_ADDRESS = RELEASES + 'ping.txt'


# --- The keys ----------------------------------------------------------------------------------------------------------
# The publish workflow builds the list from the entries and signs it with the plugin-index
# key (its own Ed25519 key, not the update key: the registry repository's protected environment holds it, and a leak
# there can never sign a FreeVideo update). No job that reads a request or a plugin has the private half. The client trusts only
# INDEX_PUBLIC_KEYS and the online key they name in root.json, refuses a list older than the last one it accepted (serial), and one signed
# more than MAX_AGE_DAYS ago, so an old list cannot bring back a version that was taken down since.
PLACEHOLDER_KEY = bytes.fromhex('d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a')  # RFC 8032 test key
# Keys: FreeVideo trusts the registry's two root keys below. Their private halves are kept offline
# and sign root.json, which names the online key the signing job uses (kept in the registry
# repository's protected environment; only the signing job, which runs main's scripts, can use it). At most two root keys at
# a time, so a new key can ship before the old one stops; a key that leaked goes into REVOKED_INDEX_KEYS, which only a
# FreeVideo update can change (an index cannot revoke keys: one signed with a leaked key could then revoke the good one).
INDEX_PUBLIC_KEYS = (bytes.fromhex('9d9b66587b59ea04d928288438479525b940b472869546ee358982513e3d060c'),   # root A and B: made and kept offline
                     bytes.fromhex('abf5ccba730acf36336572f9f2867babb1138a3d7bab740d499cdc4a4088b04a'))   # a release names both
# The root a new installation starts from (root/<n>.json): one the built-in keys signed. A FreeVideo that changes the
# built-in keys also names the first root they signed here.
FIRST_ROOT_VERSION = 1
# A and B are kept offline. Every root is signed by both (the first by the built-in pair, each later one by every
# root key of the one before it), so one leaked root key alone can neither fool a new installation nor make a new root.
# Losing one only stops new roots until a FreeVideo update names a new pair; the online key keeps signing meanwhile.
REVOKED_INDEX_KEYS = ()
# Development only: trusted when FREEVIDEO_PLUGIN_INDEX_DEV=1 and this engine is not a packaged build (no
# build-identity.json beside it), so a release never trusts it whatever its environment says.
DEV_INDEX_PUBLIC_KEY = bytes.fromhex('a1dc8b456abd758c401bc55c06e362eac21b604984771f350debb455e1f2212d')
MAX_AGE_DAYS = 14


def trusted_index_keys(environ=None, engine_folder=None):
    """The keys an index may be signed with here: the release keys, plus the development key in a development run;
    never the placeholder or a revoked key."""
    import os
    environ = os.environ if environ is None else environ
    folder = Path(__file__).parent if engine_folder is None else Path(engine_folder)
    keys = list(INDEX_PUBLIC_KEYS)
    if environ.get('FREEVIDEO_PLUGIN_INDEX_DEV') == '1' and not (folder / 'build-identity.json').exists():
        keys.append(DEV_INDEX_PUBLIC_KEY)
    return [k for k in keys if k != PLACEHOLDER_KEY and k not in REVOKED_INDEX_KEYS]


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')


def _ed25519():
    """The signature module beside the engine package. Not a plain import: in a person's own ComfyUI that folder is not on
    sys.path, and no plugin list could be checked there."""
    from .top_level_modules import load
    return load('freevideo_ed25519')


# --- The layered index: a signed root, a daily signed snapshot, files named by hash -----
# root.json names the keys: root keys (offline, at most two; they sign roots) and online keys (they sign snapshots, in
# the registry's protected environment). The client starts from the root keys built into FreeVideo (trusted_index_keys)
# and keeps the last root it accepted; a newer root must be signed by a root key of the one before it and by one of its
# own, so a new online key (or a new root key) reaches clients without a FreeVideo update, and a revoked key stops
# counting. snapshot.json lists every other file with its sha256 and size; a mirror can serve only those exact bytes.
# entries/<xx>.json: {id: entry} of the ids whose sha256 starts with xx (removed marks too, so installed copies learn
# about takedowns); summary.json.gz: one short row per listed plugin, for Discover and for finding before making.
ROOT_DOMAIN = b'FreeVideo plugin root v1\x00'
SNAPSHOT_DOMAIN = b'FreeVideo plugin snapshot v1\x00'
ROOT_DAYS = 366
SNAPSHOT_DAYS = MAX_AGE_DAYS
KEYS_AT_MOST = 2
MOST_ROOT = 64 * 1024
MOST_SNAPSHOT = 4 * 1024 * 1024
MOST_FILE = 32 * 1024 * 1024
# The second serves the same branch without an account of ours; it may be some hours behind, and an older list than the last one
# accepted is refused as anywhere (serial).
LAYER_ADDRESSES = ('https://raw.githubusercontent.com/FlashML-org/FreeVideo-plugins/dist/',
                   'https://cdn.jsdelivr.net/gh/FlashML-org/FreeVideo-plugins@dist/')
LAYER_PATH = re.compile(r'(?:root/[1-9][0-9]{0,8}\.json|root\.json|snapshot\.json|summary\.json\.gz'
                        r'|(?:entries|details|compat)/[0-9a-f]{2}\.json)')


def layer_addresses(environ=None):
    """Base addresses of the layered index to try in order; FREEVIDEO_PLUGIN_INDEX (a folder or an https address
    ending in /) alone when set, for a test registry - its signatures are checked all the same."""
    import os
    override = (environ if environ is not None else os.environ).get('FREEVIDEO_PLUGIN_INDEX', '').strip()
    return (override,) if override else LAYER_ADDRESSES


def shard(plugin_id):
    import hashlib
    return hashlib.sha256(plugin_id.encode('utf-8')).hexdigest()[:2]


def _stamp(seconds):
    import time
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(seconds))


def _seconds(stamp):
    import calendar
    import time
    return calendar.timegm(time.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ'))


def _public(seed):
    ed25519 = _ed25519()
    return ed25519.public_key(seed)


def _signed_file(signed, seeds, domain):
    ed25519 = _ed25519()
    body = _canonical(signed)
    return _canonical(dict(signed=signed, signatures=[
        dict(key=_public(seed).hex(), sig=ed25519.sign(seed, domain + body).hex()) for seed in seeds]))


def _open_signed(data, domain, most, what):
    """(signed document, [public keys whose signature checks]) or ValueError."""
    ed25519 = _ed25519()
    if not isinstance(data, (bytes, bytearray)) or len(data) > most:
        raise ValueError('the plugin list %s is unreadable' % what)
    try:
        value = json.loads(bytes(data).decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        raise ValueError('the plugin list %s is unreadable' % what)
    if not (isinstance(value, dict) and isinstance(value.get('signed'), dict)
            and isinstance(value.get('signatures'), list) and len(value['signatures']) <= 4):
        raise ValueError('the plugin list %s has an unknown form' % what)
    body = _canonical(value['signed'])
    good = []
    for row in value['signatures']:
        try:
            key, sig = bytes.fromhex(row['key']), bytes.fromhex(row['sig'])
        except (TypeError, KeyError, ValueError, AttributeError):
            continue
        if len(key) == 32 and ed25519.verify(key, domain + body, sig):
            good.append(key)
    return value['signed'], good


def _keys(value):
    return (isinstance(value, list) and len(value) <= KEYS_AT_MOST + 2
            and all(isinstance(k, str) and re.fullmatch(r'[0-9a-f]{64}', k) for k in value))


# What a FreeVideo reads of the signed files: the fields it knows, each checked; a field it does not know is ignored
# (the signature still covers it). A registry may add fields later, and a FreeVideo that refused the whole list for one
# would also stop hearing of its stop switch and takedowns. What the registry itself writes is checked strictly.
def _root_form(doc):
    return (set(doc) >= {'schema', 'version', 'expires', 'root_keys', 'online_keys', 'revoked'}
            and doc['schema'] == SCHEMA and isinstance(doc['version'], int) and not isinstance(doc['version'], bool)
            and doc['version'] >= 1 and isinstance(doc['expires'], str) and STAMP.fullmatch(doc['expires'])
            and _keys(doc['root_keys']) and 1 <= len(doc['root_keys']) <= KEYS_AT_MOST
            and _keys(doc['online_keys']) and 1 <= len(doc['online_keys']) <= KEYS_AT_MOST and _keys(doc['revoked']))


def make_root(version, root_keys, online_keys, revoked=(), *, now):
    """The root document (signed with sign_root by whoever keeps the offline root keys)."""
    doc = dict(schema=SCHEMA, version=version, expires=_stamp(now + ROOT_DAYS * 86400),
               root_keys=sorted(k.hex() for k in root_keys), online_keys=sorted(k.hex() for k in online_keys),
               revoked=sorted(k.hex() for k in revoked))
    if not _root_form(doc):
        raise ValueError(['a root names one or two root keys and one or two online keys'])
    return doc


def sign_root(doc, seeds):
    """root.json bytes. seeds: the root keys of the previous root (none for the first) and of this one."""
    return _signed_file(doc, seeds, ROOT_DOMAIN)


def verify_root(data, *, previous=None, public_keys=None, now=None, check_expiry=True):
    """The root document, when it is signed by the keys FreeVideo trusts: by every built-in root key (first root; a
    development run may use the development key alone), or by every root key of `previous` (the last accepted root
    document) and by one of its own; never older than previous, never
    expired (check_expiry=False on the way through older roots: only the last one reached must be current), never by a
    revoked key. ValueError in plain words otherwise."""
    import time
    now = time.time() if now is None else now
    signed, good = _open_signed(data, ROOT_DOMAIN, MOST_ROOT, 'root')
    if not _root_form(signed):
        raise ValueError('the plugin list root has an unknown form')
    already = set(REVOKED_INDEX_KEYS) | {PLACEHOLDER_KEY}
    if previous is not None:
        already |= {bytes.fromhex(k) for k in previous['revoked']}
    by_old = [k for k in good if k not in already]  # a new root may revoke a key that signed it as the old root
    good = [k for k in by_old if k not in {bytes.fromhex(k) for k in signed['revoked']}]
    own = {bytes.fromhex(k) for k in signed['root_keys']}
    if previous is None:
        trusted = set(trusted_index_keys() if public_keys is None else public_keys)
        built_in = trusted - {DEV_INDEX_PUBLIC_KEY}
        if not ((built_in and built_in <= set(good)) or (DEV_INDEX_PUBLIC_KEY in trusted and DEV_INDEX_PUBLIC_KEY in good)):
            raise ValueError('the plugin list is not signed by FreeVideo')
    else:
        if signed['version'] < previous['version']:
            raise ValueError('the plugin list root is older than the one already checked')
        if signed['version'] == previous['version']:
            if signed != previous:
                raise ValueError('the plugin list root changed without a new version')
            return previous
        # Every root key of the previous root signs (one leaked root key alone cannot make a root).
        before = {bytes.fromhex(k) for k in previous['root_keys']} - already
        if not before or not before <= set(by_old) or not any(k in own for k in good):
            raise ValueError('the plugin list root is not signed by FreeVideo')
    if check_expiry and now >= _seconds(signed['expires']):
        raise ValueError('the plugin list root is out of date')
    return signed


OFFICIAL_OWNERS = frozenset({'freevideo', 'flashml', 'flashml-org', 'official'})   # only FreeVideo publishes there
OPEN_FILE = 'open.json'   # {"open": true|false[, "github": true|false]}: whether FreeVideo opens plugins to people, and whether a plugin may be installed straight from a GitHub address (admins only, CODEOWNERS; no "github" = closed)
STOP_FILE = 'stop.json'   # in the registry repository; signed into the snapshot. On main only the admins change it; on the index branch, for speed, anyone who can write there can stop a plugin, and only main starts it again

MOST_STOPPED = 1000
NO_STOP = {'all_third_party': False, 'plugins': []}


def _stop_form(value):
    return (isinstance(value, dict) and type(value.get('all_third_party')) is bool and isinstance(value.get('plugins'), list)
            and len(value['plugins']) <= MOST_STOPPED
            and all(isinstance(i, str) and ID.fullmatch(i) for i in value['plugins'])
            and len(set(value['plugins'])) == len(value['plugins']))


def stop_problems(value):
    """Problems of the stop switch: {"all_third_party": true|false, "plugins": [<owner>/<name>, ...]}.

    all_third_party stops every plugin outside FreeVideo's own namespaces at once (the
    emergency switch); plugins stops these ids whole, whoever published them. The switch is signed into the snapshot with the same key,
    domain, serial and expiry as everything else: nothing unsigned (a URL, a DNS record, a GitHub file) can turn it."""
    if not (_stop_form(value) and set(value) == {'all_third_party', 'plugins'}):
        return ['stop.json must be {"all_third_party": true or false, "plugins": ["<owner>/<name>", ...]} '
                '(at most %d ids, each once)' % MOST_STOPPED]
    return []


def official(plugin_id):
    """Whether the id is in one of FreeVideo's own namespaces (the stop switch's all_third_party leaves these)."""
    return isinstance(plugin_id, str) and plugin_id.split('/', 1)[0] in OFFICIAL_OWNERS


def stopped(stop, plugin_id):
    """Why the registry's stop switch stops this plugin now: 'stopped' (by id), 'all_third_party', or None.

    stop is the last snapshot this computer verified (refresh's state['stop']). When the list cannot be fetched or
    does not verify, the caller keeps that state: a switch once seen on stays on until a newer signed snapshot (serial
    never goes back) turns it off. A computer that never verified a snapshot has NO_STOP."""
    stop = stop if _stop_form(stop) else NO_STOP
    if plugin_id in stop['plugins']:
        return 'stopped'
    if stop['all_third_party'] and not official(plugin_id):
        return 'all_third_party'
    return None


def _heats(extra):
    """{id: heat 0-100} from the details/<xx>.json shards, once there are any (plugin_stats.check_detail); what is not readable is left out."""
    out = {}
    for path, data in sorted((extra or {}).items()):
        if not re.fullmatch(r'details/[0-9a-f]{2}\.json', path):
            continue
        try:
            records = json.loads(data.decode('utf-8')).get('plugins')
        except (ValueError, AttributeError, UnicodeDecodeError):
            continue
        for record in records if isinstance(records, list) else []:
            heat = record.get('heat') if isinstance(record, dict) else None
            if isinstance(record, dict) and isinstance(record.get('id'), str) and type(heat) is int and 0 <= heat <= 100:
                out[record['id']] = heat
    return out


def needs_problem(value, plugin_id=None):
    """What is wrong with a version's `needs`, or None."""
    from . import plugin_needs
    return plugin_needs.problem_of(value, plugin_id)


def packages_problem(value):
    """What is wrong with a version's `packages`, or None."""
    from . import plugin_requirements as wanted
    if not (isinstance(value, list) and 0 < len(value) <= wanted.MOST and all(isinstance(one, str) and len(one) <= 200 and wanted.LINE.fullmatch(one) for one in value)
            and wanted.versioned(value) == value):
        return 'packages must be the lines of its requirements.txt that name a version'
    return None


def _discover_fields(entry, live_rows, newest, heat, created):
    """What the plugins page's Discover shows of a plugin, so it reads the summary alone:
    author (the first owner's login), heat, published (its first version), updated (its newest), the versions it can install with what each
    needs (so the computer finds out whether one fits it), and of the newest: what it may do, and its picture (a file in
    its repository at that version's commit; the computer fetches it from that commit only)."""
    out = dict(author=author(entry)['login'], avatar=avatar(entry), repository=entry['repository'],
               published=min(r['published_at'] for r in entry['versions']),
               versions=[[r['version'], r.get('requires_freevideo'), r['api']] for r in live_rows
                         if 'deprecated' not in r and not _before(r.get('hold_until'), created)])
    packages = {r['version']: r['packages'] for r in live_rows if r.get('packages')}
    if packages:
        out['packages'] = packages
    if heat is not None:
        out['heat'] = heat
    if newest and entry.get('folder'):
        out['folder'] = dict(path=entry['folder'], commit=newest['commit'])
    if newest:
        out['updated'] = newest['published_at']
        out['permissions'] = sorted(newest.get('permissions') or [])
        if newest.get('preview'):
            out['preview'] = dict(commit=newest['commit'], path=newest['preview'])
        if newest.get('icon'):
            out['icon'] = dict(commit=newest['commit'], path=newest['icon'])
        if newest.get('adds'):
            out['adds'] = newest['adds']
        if newest.get('holds'):
            out['holds'] = newest['holds']
        if newest.get('needs'):
            out['needs'] = sorted(newest['needs'])
    return out


def build_layers(entries, stats, serial, created, root_version, extra=None, stop=None, open_=False, github=False):
    """{path: bytes} of every file but root: entries shards, summary.json.gz and snapshot (unsigned; sign_snapshot).
    extra: files made elsewhere and listed as they are, compat/<xx>.json (FreeVideo checks what is in them) and details/<xx>.json (the counts). stop: the stop switch (stop.json; NO_STOP without one)."""
    import gzip
    import hashlib
    problems = check_folder_values(entries) + (check_stats(stats) if stats is not None else [])
    if problems:
        raise ValueError(problems)
    if not isinstance(serial, int) or isinstance(serial, bool) or serial < 1 or not STAMP.fullmatch(created or ''):
        raise ValueError(['serial must be a whole number from 1 and created a UTC time'])
    stop = NO_STOP if stop is None else stop
    if stop_problems(stop):
        raise ValueError(stop_problems(stop))
    shards = {}
    for plugin_id, entry in entries.items():
        shards.setdefault(shard(plugin_id), {})[plugin_id] = entry
    files = {'entries/%s.json' % key: _canonical(value) for key, value in sorted(shards.items())}
    counts = (stats or {}).get('plugins', {})
    heats = _heats(extra)
    rows = {}
    for plugin_id, entry in sorted(listed(entries, created).items()):
        # code: so a pasted FV code resolves to a plugin that is not installed (/freevideo/plugins/find).
        row = dict(name=entry['name'], sentence=entry.get('sentence', ''), owner=plugin_id.split('/')[0],
                   code=entry['share_code'])
        for key in ('highlights', 'official', 'i18n'):
            if entry.get(key):
                row[key] = entry[key]
        if 'based_on' in entry:
            row['based_on'] = entry['based_on']['id']
        if 'ported_from' in entry:
            row['original'] = entry['ported_from']['authors'][0]   # a port's tile shows its original author
            row['port'] = dict(repository=entry['ported_from']['repository'], porter=entry['porter']['login'])
        live_rows = [r for r in entry['versions'] if 'takedown' not in r]
        newest = max(live_rows, key=lambda r: semver(r['version'])) if live_rows else None
        if newest and (newest.get('weights_licence') or {}).get('restricted'):
            row['restricted'] = True   # its tile says that it is for non-commercial use only
        if plugin_id in counts:
            row['counts'] = counts[plugin_id]
        row.update(_discover_fields(entry, live_rows, newest, heats.get(plugin_id), created))
        if newest and newest.get('kinds'):
            row['kind'] = newest['kinds'][0]   # the plugin's main kind, as it lists them first (Discover's filter)
        if newest and newest.get('notes'):
            row['notes'] = newest['notes']   # the detail page's "what this version changes"
        if newest and newest.get('usage'):
            row['usage'] = dict(newest['usage'], commit=newest['commit'])   # the detail page's "How to use" (plugin_usage)
        if newest and newest.get('fonts'):
            row['fonts'] = newest['fonts']
        if newest and newest.get('licence'):
            row['licence'] = newest['licence']   # its own licence (the detail page; a port's original is ported_from)
        rows[plugin_id] = row
    for path, data in sorted((extra or {}).items()):
        if not (re.fullmatch(r'(?:compat|details)/[0-9a-f]{2}\.json', path) and isinstance(data, bytes)
                and len(data) <= MOST_FILE):
            raise ValueError(['%s cannot be listed in the plugin list' % path])
        files[path] = data
    files['summary.json.gz'] = gzip.compress(_canonical(dict(schema=SCHEMA, plugins=rows)), mtime=0)
    snapshot = dict(schema=SCHEMA, serial=serial, created=created,
                    expires=_stamp(_seconds(created) + SNAPSHOT_DAYS * 86400), root_version=root_version,
                    stop=dict(all_third_party=stop['all_third_party'], plugins=sorted(stop['plugins'])), open=open_ is True, github=github is True,
                    files={path: dict(sha256=hashlib.sha256(data).hexdigest(), bytes=len(data))
                           for path, data in sorted(files.items())})
    return files, snapshot


def sign_snapshot(snapshot, seed):
    """snapshot.json bytes, signed with an online key (the registry's protected environment)."""
    return _signed_file(snapshot, [seed], SNAPSHOT_DOMAIN)


def verify_snapshot(data, root, *, last_serial=0, now=None):
    """The snapshot document, when signed by an online key of `root` (not revoked), made for that root, not older
    than last_serial, not expired and not from the future; ValueError in plain words otherwise. `open` is True only
    when it says so; files of a kind this FreeVideo does not know are left out."""
    import time
    now = time.time() if now is None else now
    signed, good = _open_signed(data, SNAPSHOT_DOMAIN, MOST_SNAPSHOT, 'snapshot')
    online = {bytes.fromhex(k) for k in root['online_keys']} - {bytes.fromhex(k) for k in root['revoked']}
    if not any(k in online and k not in REVOKED_INDEX_KEYS for k in good):
        raise ValueError('the plugin list is not signed by FreeVideo')
    if not (set(signed) >= {'schema', 'serial', 'created', 'expires', 'root_version', 'stop', 'files'}
            and _stop_form(signed['stop'])
            and signed['schema'] == SCHEMA and isinstance(signed['serial'], int) and not isinstance(signed['serial'], bool)
            and all(isinstance(signed[k], str) and STAMP.fullmatch(signed[k]) for k in ('created', 'expires'))
            and isinstance(signed['root_version'], int) and isinstance(signed['files'], dict)
            and all(isinstance(f, dict) and isinstance(f.get('sha256'), str) and re.fullmatch(r'[0-9a-f]{64}', f['sha256'])
                    and isinstance(f.get('bytes'), int) and 0 <= f['bytes'] <= MOST_FILE
                    for p, f in signed['files'].items() if _layer(p))):
        raise ValueError('the plugin list has an unknown form')
    if signed['root_version'] != root['version']:
        raise ValueError('the plugin list was made for another root')
    if signed['serial'] < last_serial:
        raise ValueError('the plugin list is older than the one already checked')
    if _seconds(signed['created']) > now + 86400 or now >= _seconds(signed['expires']):
        raise ValueError('the plugin list is out of date')
    return dict(signed, open=signed.get('open') is True, github=signed.get('github') is True, files={p: f for p, f in signed['files'].items() if _layer(p)})


def _layer(path):
    return LAYER_PATH.fullmatch(path) is not None and not path.startswith('root')


def verify_file(snapshot, path, data):
    """data when it is exactly the file the snapshot names at path; ValueError otherwise (try the next mirror)."""
    import hashlib
    row = snapshot['files'].get(path)
    if row is None:
        raise ValueError('the plugin list has no file %s' % path)
    if len(data) != row['bytes'] or hashlib.sha256(data).hexdigest() != row['sha256']:
        raise ValueError('a plugin list file does not match: %s' % path)
    return data


def _online(root, revoked=()):
    return set(root['online_keys']) - set(root['revoked']) - set(revoked)


def refresh(fetch, state, *, public_keys=None, now=None, newer=None):
    """Check the layered index. fetch(path) gives the bytes at that path from one mirror (raises OSError or ValueError
    when it cannot). state: what this computer accepted last, {'root': root document or None, 'serial': n} (the
    caller keeps it). Returns (root, snapshot, new state). A newer root is walked to one version at a time, also one the
    snapshot does not name: whoever has a leaked online key goes on signing for the root that still trusts it. newer(path,
    check) gives the bytes of the first mirror that check() takes, ValueError when none does (without it, fetch's). The new
    state carries the stop switch (stopped()); on any error the caller keeps the old state, switch included."""
    import base64
    root = state.get('root')
    roots = list((state.get('signed') or {}).get('roots') or []) if root is not None else []
    if root is None:   # a new installation starts from the first root and walks forward like everyone else
        data = fetch('root/%d.json' % FIRST_ROOT_VERSION)
        root = verify_root(data, public_keys=public_keys, now=now, check_expiry=False)
        roots = [base64.b64encode(data).decode('ascii')]
    snapshot_data = fetch('snapshot.json')
    signed, _ = _open_signed(snapshot_data, SNAPSHOT_DOMAIN, MOST_SNAPSHOT, 'snapshot')
    wanted = signed.get('root_version') if isinstance(signed, dict) else None
    if isinstance(wanted, int) and not isinstance(wanted, bool) and root['version'] < wanted <= root['version'] + 50:
        while root['version'] < wanted:
            data = fetch('root/%d.json' % (root['version'] + 1))
            root = verify_root(data, previous=root, now=now, check_expiry=False)
            roots.append(base64.b64encode(data).decode('ascii'))
    if newer is None:
        def newer(path, check):
            data = fetch(path)
            check(data)
            return data

    def next_root(data):
        try:
            found = verify_root(data, previous=root, now=now, check_expiry=False)
        except Exception as error:   # noqa: BLE001 - whatever a mirror sends in its place, the next one is asked
            raise ValueError('not the next plugin list root') from error
        if found['version'] != root['version'] + 1:
            raise ValueError('not the next plugin list root')
        return found
    for _ in range(50):
        try:
            data = newer('root/%d.json' % (root['version'] + 1), next_root)
        except (OSError, ValueError, LookupError):
            break       # none, or not one of ours: a mirror cannot keep the list from being read with a made-up root
        root = next_root(data)
        roots.append(base64.b64encode(data).decode('ascii'))
    # No online key of before is good any more: the number the list had then may have been run up with a leaked one, and
    # would keep every list signed since out.
    before = state.get('root')
    last_serial = 0 if before is not None and not _online(before, root['revoked']) & _online(root) else state.get('serial', 0)
    import time
    if (time.time() if now is None else now) >= _seconds(root['expires']):
        raise ValueError('the plugin list root is out of date')  # a kept root expires too
    snapshot = verify_snapshot(snapshot_data, root, last_serial=last_serial, now=now)
    # The signed bytes go with the state, so that it is believed again only as far as they show it (kept()).
    signed = dict(roots=roots, snapshot=base64.b64encode(snapshot_data).decode('ascii'))
    return root, snapshot, dict(root=root, serial=snapshot['serial'], stop=snapshot['stop'], open=snapshot.get('open', False),
                                github=snapshot.get('github') is True, signed=signed)


MOST_KEPT_ROOTS = 60   # a longer chain is not kept: the first root is read afresh instead


def kept(state, *, public_keys=None):
    """refresh()'s state as kept on this computer, believed only as far as the signed bytes it carries show it again: a
    root chain from a key FreeVideo trusts (verify_root, one version at a time) and a snapshot signed for its last
    root. The file's other fields are never read: anything on this computer can write it (a plugin that pins its
    serial far ahead would otherwise refuse every real snapshot as older, its stop switch included). Expiry is not
    checked here (refresh checks it against the clock); a stop the registry signed stays known offline.
    {'root', 'serial', 'stop', 'open', 'snapshot', 'signed'}, or None (the caller starts from nothing)."""
    import base64
    import binascii
    signed = state.get('signed') if isinstance(state, dict) else None
    if not (isinstance(signed, dict) and isinstance(signed.get('roots'), list) and 1 <= len(signed['roots']) <= MOST_KEPT_ROOTS
            and all(isinstance(r, str) for r in signed['roots']) and isinstance(signed.get('snapshot'), str)):
        return None
    try:
        data = base64.b64decode(signed['snapshot'], validate=True)
        body, _ = _open_signed(data, SNAPSHOT_DOMAIN, MOST_SNAPSHOT, 'snapshot')
        made = _seconds(body['created'])   # the signature over it is checked by verify_snapshot below
        root = None
        for text in signed['roots']:
            root = verify_root(base64.b64decode(text, validate=True), previous=root, public_keys=public_keys,
                               check_expiry=False)
        snapshot = verify_snapshot(data, root, now=made)
    except (ValueError, TypeError, KeyError, AttributeError, binascii.Error):
        return None
    # open: whether plugins are open to people (open.json, signed into the snapshot; missing = not open).
    return dict(root=root, serial=snapshot['serial'], stop=snapshot['stop'], open=snapshot.get('open') is True, github=snapshot.get('github') is True, snapshot=snapshot,
                signed=dict(roots=list(signed['roots']), snapshot=signed['snapshot']))


def kept_entries(snapshot, shards, verified=None):
    """{id: entry} from entry shards kept on this computer ({path: base64 bytes}), each checked again against the
    snapshot (kept()'s); a shard that does not match it, or is not well formed, is left out. `verified` (a set) gets
    the paths that checked."""
    import base64
    import binascii
    out = {}
    for path, text in (shards.items() if isinstance(shards, dict) else ()):
        if not (isinstance(path, str) and path.startswith('entries/') and path in snapshot['files'] and isinstance(text, str)):
            continue
        try:
            values = json.loads(verify_file(snapshot, path, base64.b64decode(text, validate=True)).decode('utf-8'))
        except (ValueError, binascii.Error, UnicodeDecodeError):
            continue
        key = path[len('entries/'):-len('.json')]
        if not isinstance(values, dict) or any(shard(i) != key for i in values):
            continue
        out.update(readable(values))
        if verified is not None:
            verified.add(path)
    return out


def entries_for(ids, fetch, snapshot):
    """{id: entry} for these ids (removed marks included; live() drops them), from their checked shards."""
    out = {}
    for key in sorted({shard(i) for i in ids}):
        path = 'entries/%s.json' % key
        if path not in snapshot['files']:
            continue
        shard_entries = json.loads(verify_file(snapshot, path, fetch(path)).decode('utf-8'))
        if not isinstance(shard_entries, dict) or any(shard(i) != key for i in shard_entries):
            raise ValueError('the plugin list has problems: entry in the wrong shard')
        out.update(readable({i: e for i, e in shard_entries.items() if i in ids}))
    return out


def summary(fetch, snapshot):
    """{id: short row} of every listed plugin (Discover, and finding before making)."""
    import gzip
    data = verify_file(snapshot, 'summary.json.gz', fetch('summary.json.gz'))
    value = json.loads(gzip.decompress(data).decode('utf-8'))
    if not (isinstance(value, dict) and value.get('schema') == SCHEMA and isinstance(value.get('plugins'), dict)):
        raise ValueError('the plugin list has an unknown form')
    return {i: row for i, row in value['plugins'].items() if ID.fullmatch(i)}


def archive_addresses(plugin_id, version):
    """Addresses of one version's archive, to try in order. Whichever serves it, only bytes with the entry's sha256 count."""
    if not ID.fullmatch(plugin_id) or semver(version) is None:
        raise ValueError('not a plugin id and version: %r %r' % (plugin_id, version))
    owner, name = plugin_id.split('/')
    return tuple(a.format(folder=folder_name(plugin_id), owner=owner, name=name, version=version) for a in ARCHIVE_ADDRESSES)


def ping_address(plugin_id):
    """A tiny file whose downloads could give an active count. Not used: no FreeVideo downloads it."""
    if not ID.fullmatch(plugin_id):
        raise ValueError('not a plugin id: %r' % (plugin_id,))
    return PING_ADDRESS.format(folder=folder_name(plugin_id))

def derived(entries):
    """{id: how many plugins name it in based_on} (direct children only): "N versions made from it"."""
    out = {}
    for entry in live(entries).values():
        if 'based_on' in entry:
            out[entry['based_on']['id']] = out.get(entry['based_on']['id'], 0) + 1
    return out


SOURCES = ('github', 'modelscope')


def check_stats(value):
    """Problems of stats/plugins.json, written by the registry only, from the download numbers GitHub and ModelScope show (FreeVideo reports nothing):
    {"schema": 1, "at": "<UTC time>",
     "plugins": {"<id>": {"installs": {"github": n, "modelscope": n or null}, "derived": n}}}
    installs: downloads of the plugin's archives per mirror (updates count too: times, not people); null = that mirror
    cannot be counted, shown as not counted, never estimated. derived: derived() at that time ("made from it N times").
    No works count in v1: it would need reporting from users' machines."""
    if not (isinstance(value, dict) and set(value) == {'schema', 'at', 'plugins'} and value['schema'] == SCHEMA
            and isinstance(value['at'], str) and STAMP.fullmatch(value['at']) and isinstance(value['plugins'], dict)):
        return ['stats must be {"schema": 1, "at": "<UTC time>", "plugins": {...}}']

    def count(n, may_be_null=False):
        return (n is None and may_be_null) or (isinstance(n, int) and not isinstance(n, bool) and n >= 0)
    problems = []
    for plugin_id, counts in sorted(value['plugins'].items()):
        installs = counts.get('installs') if isinstance(counts, dict) else None
        if not (ID.fullmatch(plugin_id) and isinstance(counts, dict) and set(counts) == {'installs', 'derived'}
                and count(counts['derived']) and isinstance(installs, dict) and set(installs) == set(SOURCES)
                and count(installs['github']) and count(installs['modelscope'], may_be_null=True)):
            problems.append('%s: counts must be installs {github: n, modelscope: n or null} and derived, whole numbers '
                            'from 0' % plugin_id)
    return problems


def installs(stats, plugin_id):
    """{"total": n, "sources": [mirrors counted]} for one plugin: only counted mirrors add up; none counted = 0."""
    counts = ((stats or {}).get('plugins', {}).get(plugin_id) or {}).get('installs') or {}
    counted = [s for s in SOURCES if isinstance(counts.get(s), int)]
    return dict(total=sum(counts[s] for s in counted), sources=counted)


def author_pages(entries, stats=None):
    """{account id: {"login", "plugins": [ids, newest registration first], "installs": n, "sources": [mirrors counted]}}
    for the author pages. A plugin belongs to the page of its author (first owner); stats are check_stats-shaped or
    None (counts 0). The page names the mirrors its number comes from (labelled, never estimated)."""
    pages = {}
    for plugin_id, entry in live(entries).items():
        who = author(entry)
        page = pages.setdefault(who['id'], dict(login=who['login'], avatar=AVATAR % who['id'], plugins=[], installs=0,
                                                sources=[]))
        page['plugins'].append(plugin_id)
        counted = installs(stats, plugin_id)
        page['installs'] += counted['total']
        page['sources'] = [s for s in SOURCES if s in page['sources'] or s in counted['sources']]
    for page in pages.values():
        page['plugins'].sort(key=lambda i: (entries[i]['versions'][0]['published_at'], i), reverse=True)
    return pages
