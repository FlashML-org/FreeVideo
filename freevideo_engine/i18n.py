"""Interface languages on the Python side: which language files there are and which one a wanted language gets.

The rule is the one in web/i18n.js (negotiate); tests/i18n_negotiate_cases.json holds the cases both must pass.
A language file is web/locales/<tag>.json with a "_meta" entry ({"name": "繁體中文", "dir": "ltr"}); adding a language
is adding such a file. Nothing here reads settings or changes what is shown yet.

An installation carries these files as one, web/locales/packed.txt (scripts/pack_languages.py writes it; carried says when it
stands in for them): a file of its own always comes first, and every reader asks language_file or language_bytes.
"""
import base64
import functools
import hashlib
import json
import re
import zlib
from pathlib import Path

LOCALES = Path(__file__).resolve().parents[1] / 'web' / 'locales'
TRADITIONAL_REGIONS = ('tw', 'hk', 'mo')
# Only ASCII spaces are taken off a tag, so this side and web/i18n.js agree (str.strip and String.trim differ).
ASCII_SPACE = ' \t\n\r\f'


def negotiate(requested, available, fallback='en'):
    """The language file for a list of wanted languages (most wanted first), from the tags there are. For each wanted
    language: the same tag; for Chinese, the script (Taiwan, Hong Kong and Macau read Traditional, everything else
    Simplified); a shorter form of the tag (es-419 -> es); then any file of the same language (pt-PT -> pt-BR). A single
    tag (the launcher's "zh-TW") counts as a list of one."""
    have = {tag.lower(): tag for tag in sorted(available)}
    if isinstance(requested, str):
        requested = [requested]
    for raw in requested or ():
        tag = str(raw if raw is not None else '').strip(ASCII_SPACE).replace('_', '-').lower()
        if not tag:
            continue
        if tag in have:
            return have[tag]
        parts = tag.split('-')
        if parts[0] == 'zh':
            traditional = 'hant' in parts or ('hans' not in parts and parts[-1] in TRADITIONAL_REGIONS)
            script = 'zh-hant' if traditional else 'zh-hans'
            if script in have:
                return have[script]
        for n in range(len(parts) - 1, 0, -1):
            shorter = '-'.join(parts[:n])
            if shorter in have:
                return have[shorter]
        same = next((key for key in have if key.split('-')[0] == parts[0]), None)
        if same:
            return have[same]
    return fallback


# The two languages written in the code (t(en, zh)); their files in web/locales are the collector's output and do not ship.
BUILT_IN = {'en': {'name': 'English', 'dir': 'ltr'}, 'zh-Hans': {'name': '简体中文', 'dir': 'ltr'}}


def interface_language(setting, system=None, folder=None):
    """The language the interface shows for a saved setting: 'auto' (or nothing) follows the system language, anything
    else is a wanted tag ('en', 'zh', a locale string an older version saved such as 'zh_cn', 'zh-TW'). English and
    Simplified Chinese are written in the code; any other language needs its file."""
    setting = str(setting or '').strip(ASCII_SPACE)
    if not setting or setting.lower() == 'auto':
        setting = system() if callable(system) else system
    return negotiate([setting], interface_languages(folder))


def interface_languages(folder=None):
    """Every language the interface can show, {tag: {"name", "dir"}}: the two in the code and every language file."""
    return {**available_languages(LOCALES if folder is None else folder), **BUILT_IN}


PACKED = 'packed.txt'
_packed_read = {}


def packed(folder=None):
    """What packed.txt of a folder holds, {"keys": ..., "languages": {tag: {"sha256", "indent", "meta", "words"}}}, or None without
    one that can be read. The sentences stay packed (_unpacked)."""
    path = Path(LOCALES if folder is None else folder) / PACKED
    try:
        stat = path.stat()
        stamp = stat.st_mtime_ns, stat.st_size
        known = _packed_read.get(str(path))
        if known is None or known[0] != stamp:
            value = json.loads(path.read_text(encoding='utf-8'))
            known = _packed_read[str(path)] = (stamp, value if value.get('format') == 1 and isinstance(value.get('languages'), dict) else None)
        return known[1]
    except (OSError, ValueError, AttributeError, RecursionError):
        return None


def _small(text):
    return json.loads(zlib.decompress(base64.b64decode(text)))


_keys = functools.lru_cache(maxsize=1)(_small)      # the same for every language: unpacked once where all are read, one after the other


def _unpacked(held, tag):
    """One language of packed.txt as its own file has it: _meta, then every sentence it has in the order of the keys."""
    row = held['languages'][tag]
    return {'_meta': row['meta'], **{key: word for key, word in zip(_keys(held['keys']), _small(row['words'])) if word is not None}}


def as_written(words, indent):
    """A language file's own text: what it was before it was packed, to the byte."""
    return (json.dumps(words, ensure_ascii=False, indent=indent) + '\n').encode('utf-8')


def language_bytes(tag, folder=None):
    """The language file of a tag as bytes: the file itself, else as packed.txt holds it. OSError without either."""
    folder = Path(LOCALES if folder is None else folder)
    try:
        return (folder / (tag + '.json')).read_bytes()
    except FileNotFoundError:
        held = packed(folder)
        if held is None or tag not in held['languages']:
            raise
    try:
        return as_written(_unpacked(held, tag), held['languages'][tag]['indent'])
    except (ValueError, KeyError, TypeError, zlib.error) as error:
        raise OSError('packed.txt cannot be read') from error


def language_file(tag, folder=None):
    """What language_bytes holds. OSError or ValueError where it cannot be read."""
    return json.loads(language_bytes(tag, folder).decode('utf-8'))


def language_tags(folder=None):
    """The name of every file there is or packed.txt holds, languages or not (available_languages)."""
    folder = Path(LOCALES if folder is None else folder)
    return sorted({path.stem for path in folder.glob('*.json')} | set((packed(folder) or {}).get('languages', ())))


def carried(folder):
    """The names in this folder an installation does not carry: each file packed.txt holds exactly as it is now; packed.txt itself
    where it holds none of them so. A file changed after it was written is carried and comes first: nobody has to remember to write
    it again, an old one only makes the package larger."""
    folder = Path(folder)
    held = (packed(folder) or {}).get('languages', {})
    files = {tag: folder / (tag + '.json') for tag in held if (folder / (tag + '.json')).is_file()}
    same = {path.name for tag, path in files.items() if hashlib.sha256(path.read_bytes()).hexdigest() == held[tag]['sha256']}
    return same or ({PACKED} if len(files) == len(held) else set())


# path -> (st_mtime_ns, st_size, _meta or None). The page asks for the language list on every load, and the files are
# large (every string of the interface), so each file is read again only when its time or size changes.
_META_CACHE = {}


def _meta_of(content):
    try:
        return json.loads(content.decode('utf-8')).get('_meta')
    except (ValueError, AttributeError, RecursionError):
        return None


def _file_meta(path):
    """The _meta of one language file, or None (unreadable, not JSON, or no _meta), read again only after it changes."""
    key = str(path)
    try:
        stat = path.stat()
    except OSError:
        _META_CACHE.pop(key, None)
        return None
    known = _META_CACHE.get(key)
    if known is not None and known[0] == stat.st_mtime_ns and known[1] == stat.st_size:
        return known[2]
    try:
        meta = _meta_of(path.read_bytes())
    except OSError:
        meta = None
    _META_CACHE[key] = (stat.st_mtime_ns, stat.st_size, meta)
    return meta


def available_languages(folder=LOCALES, drafts=False):
    """{tag: {"name": its own name, "dir": "ltr" or "rtl"}} for every language file in the folder that is ready to show
    (_meta.ready is true once its screens are signed); drafts=True lists the others too. A file without a _meta name
    (the collector's list of calls, a broken file) is not a language. A draft is still read when a page asks for it by
    name (?freevideo_lang=ru), so it can be checked before it is offered."""
    result, folder = {}, Path(folder)
    held = (packed(folder) or {}).get('languages', {})
    for tag in language_tags(folder):
        path = folder / (tag + '.json')
        meta = held[tag].get('meta') if tag in held and not path.exists() else _file_meta(path)
        if isinstance(meta, dict) and isinstance(meta.get('name'), str) and meta['name'].strip() and (drafts or meta.get('ready') is True):
            result[tag] = {'name': meta['name'], 'dir': 'rtl' if meta.get('dir') == 'rtl' else 'ltr'}
    return result


# Words read back from text: what a person types ("Cut:", "@Image2", "Subject 1") and what the page wrote in its own
# language. A language file names its own in _meta.keywords, e.g. {"cut": ["Corte"], "subject": ["Sujeto"],
# "image": ["Imagen"]}; the built-in words (English and Chinese, Simplified and Traditional) always work. This is the
# rule of web/i18n.js (keywordsIn, keywordWords); tests/i18n_keywords_cases.json holds the cases both must pass.
KEYWORD_KINDS = ('cut', 'subject', 'image')
BUILT_IN_KEYWORDS = {'cut': ('切', 'cut', 'CUT', 'Cut'), 'subject': ('主体', '主體', 'Subject'), 'image': ('图', '圖', 'Image')}
MAX_KEYWORDS = 8
MAX_KEYWORD_LENGTH = 24
# \s of ECMAScript, so this side and the page agree on what a space is.
_SPACE = '\t\n\v\f\r \xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff'
_BAD_KEYWORD = re.compile('[:：@<>0-9\r\n\t]|^[' + _SPACE + ']|[' + _SPACE + ']$|[' + _SPACE + ']{2,}')


def keyword_list(words):
    """The valid words of a list, once each, at most MAX_KEYWORDS (a word holds no colon, digit, mark of a mention or
    tag or line break and is at most 24 characters)."""
    if not isinstance(words, (list, tuple)):
        return []
    good = []
    for word in words:
        if isinstance(word, str) and 1 <= len(word) <= MAX_KEYWORD_LENGTH and not _BAD_KEYWORD.search(word) and word not in good:
            good.append(word)
    return good[:MAX_KEYWORDS]


def keywords_in(meta):
    """{kind: [words]} a language file's _meta names; a kind it does not name has none."""
    given = meta.get('keywords') if isinstance(meta, dict) else None
    given = given if isinstance(given, dict) else {}
    return {kind: keyword_list(given.get(kind)) for kind in KEYWORD_KINDS}


def _spellings(word, kind):
    """How a word is read: as written, in capitals and with a capital first letter, and for a cut in lower case too. An image
    or subject word is not read in lower case unless the language file wrote it so ("image 4", "una imagen 4K")."""
    if kind == 'cut':
        return [word, word.lower(), word.upper(), word[:1].upper() + word[1:]]
    return [word, word.upper(), word[:1].upper() + word[1:]]


def keyword_words(kind, own=()):
    """Every word of a kind that is read: the built-in ones, then the language's own (see _spellings), longest first.
    The page reads an image or subject word of the language's own only where it stands on its own, not after a letter or
    digit and not before a quantity such as "4K" (web/i18n.js keywordSource); the engine reads no such word."""
    words = list(BUILT_IN_KEYWORDS[kind])
    for word in keyword_list(own):
        words.extend(_spellings(word, kind))
    return sorted(dict.fromkeys(words), key=lambda w: (-len(w), w))


def language_keywords(tag, folder=LOCALES):
    """The keywords of a language file (any file, ready or not, as a page can ask for a draft by name); no words for a
    language without a file or without keywords. `tag` is negotiated like a wanted language (pt-PT reads pt-BR's file)."""
    available = available_languages(folder, drafts=True)
    chosen = negotiate([tag], available, fallback=None) if tag else None
    if not chosen:
        return {kind: [] for kind in KEYWORD_KINDS}
    try:
        meta = language_file(chosen, folder).get('_meta')
    except (OSError, ValueError, AttributeError, RecursionError):
        meta = None
    return keywords_in(meta)


def all_keywords(kind, folder=LOCALES):
    """The words of a kind in every language file: for a server that does not know which language wrote a text."""
    words = []
    for tag in available_languages(folder, drafts=True):
        for word in language_keywords(tag, folder)[kind]:
            if word not in words:
                words.append(word)
    return words[:MAX_KEYWORDS * 64]


# The language list (the launcher's language key, the page's settings): languages in this order first, the rest by tag.
# Each is shown by its own name; the English name is for search only.
LANGUAGE_ORDER = ('zh-Hans', 'zh-Hant', 'en', 'es', 'pt-BR', 'ru', 'uk', 'pl', 'ja', 'ko', 'fr', 'de', 'tr', 'id', 'vi', 'it', 'ar', 'fa')
ENGLISH_NAMES = {'zh-Hans': 'Chinese Simplified', 'zh-Hant': 'Chinese Traditional', 'en': 'English', 'es': 'Spanish',
                 'pt-BR': 'Portuguese Brazil', 'ru': 'Russian', 'uk': 'Ukrainian', 'pl': 'Polish', 'ja': 'Japanese', 'ko': 'Korean',
                 'fr': 'French', 'de': 'German', 'tr': 'Turkish', 'id': 'Indonesian', 'vi': 'Vietnamese', 'it': 'Italian',
                 'ar': 'Arabic', 'fa': 'Persian'}


def language_choices(folder=None):
    """[{"tag", "name" (its own), "english", "dir"}] for every language the interface can show, in list order."""
    languages = interface_languages(folder)
    rank = {tag: index for index, tag in enumerate(LANGUAGE_ORDER)}
    return [dict(tag=tag, name=meta['name'], english=ENGLISH_NAMES.get(tag, tag), dir=meta.get('dir', 'ltr'))
            for tag, meta in sorted(languages.items(), key=lambda item: (rank.get(item[0], len(rank)), item[0]))]

# Looking up text (the launcher and Python side; web/i18n.js lookup is the same rule).
KEY_SEPARATOR = '␟'
CODE_LANGUAGES = ('en', 'zh-Hans')   # their text is the en and zh written in the code, never read from a file
_catalogs = {}


def fill(text, values):
    """{name} placeholders filled from values; a name values does not hold stays as written."""
    import re
    return re.sub(r'\{(\w+)\}', lambda match: str(values[match.group(1)]) if match.group(1) in values else match.group(0),
                  str(text))


def made_from(pairs, en, zh):
    """(English, Chinese, values) for a text in both languages that fill() made from one of pairs: the first pair whose
    two texts read as en and zh with the same {name} values. None when no pair does."""
    for pair in pairs:
        values = _read_as(pair[0], en)
        if values is not None and _read_as(pair[1], zh) == values:
            return pair[0], pair[1], values
    return None


_patterns = {}


def _read_as(text, filled):
    """The {name} values that fill(text, values) would turn into filled, or None when it cannot be made from text. A value
    never spans lines: a card is looked up line by line."""
    pattern = _patterns.get(text)
    if pattern is None:
        parts, names = re.split(r'\{(\w+)\}', text), set()
        source = ''
        for k, part in enumerate(parts):
            if k % 2 == 0:
                source += re.escape(part)
            else:
                source += '(?P=%s)' % part if part in names else '(?P<%s>.+?)' % part
                names.add(part)
        pattern = _patterns[text] = re.compile(source)
    found = pattern.fullmatch(filled)
    return found.groupdict() if found else None


PLURAL_FORMS = ('zero', 'one', 'two', 'few', 'many', 'other')
# Languages whose nouns do not change with the number: every number reads as 'other'.
_PLURAL_OTHER_ONLY = {'ja', 'ko', 'zh', 'vi', 'id', 'th', 'ms'}


def plural_form(language, number):
    """The CLDR cardinal plural form of a number in a language, as Intl.PluralRules gives it in the page (one, few, many,
    other), for the languages FreeVideo has files for; tests/i18n_plural_cases.json holds the browser's answers."""
    try:
        n = abs(float(number))
    except (TypeError, ValueError):
        return 'other'
    if n != n or n == float('inf'):
        return 'other'
    whole = n == int(n)
    i = int(n)
    base = str(language or '').replace('_', '-').split('-')[0].lower()
    if base in _PLURAL_OTHER_ONLY:
        return 'other'
    if base in ('ru', 'uk'):
        if not whole:
            return 'other'
        if i % 10 == 1 and i % 100 != 11:
            return 'one'
        if 2 <= i % 10 <= 4 and not 12 <= i % 100 <= 14:
            return 'few'
        return 'many'
    if base == 'pl':                                          # 21 is "many" here, not "one" as in Russian
        if not whole:
            return 'other'
        if i == 1:
            return 'one'
        return 'few' if 2 <= i % 10 <= 4 and not 12 <= i % 100 <= 14 else 'many'
    if base in ('fr', 'pt') and str(language).lower() != 'pt-pt':
        return 'one' if i in (0, 1) else 'other'
    return 'one' if whole and i == 1 else 'other'


def plural_text(entry, values, language):
    """An entry written as plural forms ({"one": ..., "few": ..., "many": ..., "other": ...}) as the text for the number in
    values: the placeholder its "_by" names, else n, else count. A form the entry lacks, or no number, gives "other".
    A string is itself; anything else is None. web/i18n.js pluralText."""
    if isinstance(entry, str):
        return entry
    if not isinstance(entry, dict) or not isinstance(entry.get('other'), str):
        return None
    name = entry.get('_by') if isinstance(entry.get('_by'), str) else next((k for k in ('n', 'count') if values and k in values), None)
    form = plural_form(language, values[name]) if name and values and name in values else 'other'
    return entry[form] if form in PLURAL_FORMS and isinstance(entry.get(form), str) else entry['other']


def lookup(catalog, en, zh, values=None, language=None):
    """A language file's text for a pair: the entry for the English and Chinese together (when the English has more than
    one meaning), then for the English alone, then the English itself. An entry with plural forms gives the one for the
    number in values, by the plural rules of language (the file's own tag when it was read by catalog())."""
    meta_tag = (catalog.get('_meta') or {}).get('tag') if isinstance(catalog, dict) and isinstance(catalog.get('_meta'), dict) else None
    rules = language or meta_tag

    def own(key):
        value = catalog.get(key) if isinstance(catalog, dict) else None
        return plural_text(value, values, rules) if key != '_meta' else None
    text = own(en + KEY_SEPARATOR + zh)
    text = own(en) if text is None else text
    if text is None:
        # A file whose fallback is zh-Hans (Traditional Chinese) shows text it does not hold as the code's Simplified
        # Chinese in its own characters, not as English: the rule of web/i18n.js lookup.
        meta = catalog.get('_meta') if isinstance(catalog, dict) else None
        text = from_simplified(catalog, zh) if isinstance(meta, dict) and meta.get('fallback') == 'zh-Hans' else en
    return fill(text, values) if values else text


_char_tables = {}


def from_simplified(catalog, text):
    """Simplified Chinese text in the characters of a file's _meta.chars (pairs of a Simplified character and the one it
    becomes); the text itself when the file has none. web/i18n.js fromSimplified."""
    meta = catalog.get('_meta') if isinstance(catalog, dict) else None
    chars = meta.get('chars') if isinstance(meta, dict) else None
    if not isinstance(chars, str) or not chars:
        return str(text)
    table = _char_tables.get(chars)
    if table is None:
        table = _char_tables[chars] = dict(zip(chars[0::2], chars[1::2]))
    return ''.join(table.get(ch, ch) for ch in str(text))


def catalog(language, folder=None):
    """The entries of a language file ({} for the code's own languages, a missing file or an unreadable one). Read once."""
    folder = LOCALES if folder is None else folder
    key = (str(folder), language)
    if key not in _catalogs:
        value = {}
        if language and language not in CODE_LANGUAGES and '/' not in language and '\\' not in language:
            try:
                loaded = language_file(language, folder)
                if isinstance(loaded, dict):
                    # Texts, and entries with plural forms (an object whose "other" is a text).
                    value = {k: v for k, v in loaded.items() if k != '_meta'
                             and (isinstance(v, str) or isinstance(v, dict) and isinstance(v.get('other'), str))}
                    # What a missing entry falls back to (web/i18n.js lookup): Traditional Chinese reads the code's
                    # Simplified Chinese in its own characters.
                    meta = loaded.get('_meta') if isinstance(loaded.get('_meta'), dict) else {}
                    kept = {k: meta[k] for k in ('fallback', 'chars') if isinstance(meta.get(k), str)}
                    # Its plural rules are the file's language.
                    value['_meta'] = dict(kept, tag=language)
            except (OSError, ValueError):
                pass
        _catalogs[key] = value
    return _catalogs[key]


def code_language(language):
    """The code language a tag reads as during the change-over: 'zh' (and any zh-Hans form) is Simplified Chinese."""
    tag = str(language or '').replace('_', '-').lower()
    if tag == 'zh' or tag.startswith('zh-hans') or tag in ('zh-cn', 'zh-sg'):
        return 'zh-Hans'
    return 'en' if tag in ('', 'en') or tag.startswith('en-') else language


def tr(en, zh, language, values=None, folder=None):
    """The text for a pair in a language: the code's own English or Chinese, else the language file's entry (English
    when it has none). {name} placeholders are filled from values in every language."""
    language = code_language(language)
    if language == 'zh-Hans':
        return fill(zh, values) if values else zh
    if language == 'en':
        return fill(en, values) if values else en
    return lookup(catalog(language, folder), en, zh, values, language)
