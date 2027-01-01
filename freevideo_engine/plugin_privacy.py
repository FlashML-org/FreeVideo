"""Privacy scan before a plugin is published.

clean(files, works, declared) takes the plugin's files ({relative path: bytes}) and returns what may go public:
- only files of a known kind (code, text, pictures: ALLOWED) and those plugin.json names (declared). Anything else is
  left out and reported; one that plugin.json or the plugin's code names is refused instead, so a plugin never goes out
  without a file it needs;
- files that are never published (NEVER: .env, keys and certificates, logs, caches, system files, hidden files) are left
  out whatever plugin.json, .gitignore or the file's kind say;
- text files with personal information replaced: file paths of this computer, the user name and computer name, e-mail
  addresses, and the names of the person's works. In code only inside comments and strings, and a word the plugin itself
  uses (a name in its code, one of its files, its id) only in sentences: a person called Max keeps their max(). The account a plugin
  is published from is public, so a computer named like it is not taken out of the plugin's licence and links;
- files with a key or a token named in `secrets`: publishing stops there, the person or the AI takes it out;
- binary files other than pictures and the example video refused: they cannot be read for personal information. So is a
  picture or video that cannot be read to its end.
What it replaced never blocks; it is reported by kind for the confirmation card ("Removed 3 items: file paths 2, user
name 1"). What a picture or video carries besides what is seen and heard (place, time, device) goes (plugin_media); what
it shows nobody can check, so the preview names each (`media`) for the person to look at.
"""
from __future__ import annotations

import ast
import builtins
import getpass
import json
import keyword
import os
import platform
import re
import warnings
from pathlib import PurePosixPath

from . import plugin_media

KINDS = ('path', 'user', 'computer', 'email', 'key', 'work', 'metadata')
MEDIA = ('.mp4', '.jpg', '.jpeg', '.png', '.webp')
# What is published: the usual kinds of code, text and pictures. A video, or a file of another kind, only when plugin.json
# names it (anywhere: "example-video", "icon", or a list of its own such as "files").
ALLOWED = ('.py', '.pyi', '.js', '.mjs', '.cjs', '.jsx', '.ts', '.tsx', '.css', '.scss', '.html', '.htm', '.vue', '.json', '.toml',
           '.yaml', '.yml', '.glsl', '.wgsl', '.frag', '.vert', '.hlsl', '.metal', '.cube', '.md', '.txt', '.rst', '.csv',
           '.tsv', '.srt', '.vtt', '.ass', '.lrc', '.svg', '.jpg', '.jpeg', '.png', '.webp')
CODE = ('.py', '.js', '.mjs', '.cjs', '.jsx', '.ts', '.tsx', '.css', '.scss', '.html', '.htm', '.vue', '.svg')
PLAIN_NAMES = re.compile(r'(readme|licen[cs]e|copying|notice|changelog|authors|contributors)([-_.][^/]*)?', re.I)
# Never published, whatever else says so. Names are matched per part of the path, so a folder named .env counts too.
NEVER = re.compile(
    r'(^|/)('
    r'\.(?!gitignore$)[^/]*(/|$)|'                                     # hidden: .git, .env, .envrc, .ssh, .npmrc, .DS_Store
    r'[^/]*\.env(\.[^/]*)?(/|$)|'                                      # prod.env, prod.env.local
    r'[^/]*\.(pem|key|p12|pfx|p8|crt|cer|der|csr|jks|keystore|kdbx?|ppk|asc|gpg|pgp|ovpn)(\.(bak|old|orig|txt|\d+))?$|'
    r'id_(rsa|dsa|ed25519|ecdsa)[^/]*$|_?netrc$|known_hosts$|'
    r'(credentials?|secrets?|service[-_]account[^/]*)(\.(json|ya?ml|toml|ini|txt|cfg|conf|csv))?$|secrets/|'
    r'logs?(/|\.txt$|$)|[^/]*\.log(\.[^/]*)?$|'
    r'(__pycache__|node_modules|venv|caches?|outputs|te?mp)/|[^/]*\.(pyc|pyo|tmp|temp|bak|old|orig|swp|swo|dmp)$|[^/]*~$|'
    r'(thumbs|ehthumbs)\.db$|desktop\.ini$'
    r')', re.I)
TEXT_LIMIT = 2_000_000
PLACEHOLDER = {'path': '<path>', 'user': '<user>', 'computer': '<computer>', 'email': '<email>', 'key': '<removed key>',
               'work': '<work>'}
# Each reads a file once, however it is made: the registry runs them over strangers' files.
KEY_PATTERNS = (
    r'gh[pousr]_[A-Za-z0-9]{30,}', r'github_pat_[A-Za-z0-9_]{40,}', r'(?<![A-Za-z0-9_-])sk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}',
    r'A[KS]IA[0-9A-Z]{16}', r'ya29\.[A-Za-z0-9_-]{20,}', r'GOCSPX-[A-Za-z0-9_-]{20,}', r'hf_[A-Za-z0-9]{30,}', r'xox[abposr]-[A-Za-z0-9-]{10,}', r'AIza[0-9A-Za-z_-]{35}',
    r'glpat-[A-Za-z0-9_-]{20,}', r'[sr]k_(?:live|test)_[A-Za-z0-9]{20,}', r'npm_[A-Za-z0-9]{36}',
    r'(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}',
    r'(?i:\bbearer) {1,4}(?=[A-Za-z._~+/-]{0,200}\d)[A-Za-z0-9._~+/-]{20,400}',
    r'[?&](?:access_)?token=(?=[A-Za-z_.%-]{0,200}\d)[A-Za-z0-9_.%-]{16,400}',
    # A link to a FreeVideo on somebody's own network, with the code that opens it.
    r'https?://(?:localhost|127\.|10\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.|[A-Za-z0-9-]{1,63}\.local\b)[^\s"\'<>?]{0,200}\?(?:[^\s"\'<>&]{0,200}&(?:amp;)?){0,8}key=[A-Za-z0-9_-]{4,200}',
    r'-----BEGIN [A-Z ]*PRIVATE KEY-----(?:(?!-----BEGIN)[\s\S])*?-----END [A-Z ]*PRIVATE KEY-----', r'-----BEGIN [A-Z ]*PRIVATE KEY',
)
# A value written beside a name such as api_key: quoted in code ("api_key": "..." too), bare in a text or settings file.
# A stand-in ("your-key-here", "<token>", "${TOKEN}", "--fv-token") is not a key.
NAMED = r'(?i)(?<![A-Za-z0-9])(?:api[_-]?key|secret|token|password|passwd|access[_-]?key)'
NOT_A_KEY = r'(?!your|my[-_]|<|\$|\{|--|\*|\.\.\.|xxx|example|placeholder|change[-_]?me|insert|password["\']|[\w./-]{1,200}\.(?:json|txt|model|bin|safetensors|py|js|css|png|svg)["\'])'
NAMED_QUOTED = NAMED + r'["\']?\s{0,20}[:=]\s{0,20}["\']' + NOT_A_KEY + r'[^"\'\s]{8,}["\']'
NAMED_BARE = NAMED + r'\s{0,20}[:=]\s{0,20}' + NOT_A_KEY + r'(?=[^\s\d]{0,200}\d)[A-Za-z0-9_\-+/=.]{16,400}(?=\s|$)'
BARE_IN = ('.txt', '.md', '.rst', '.yaml', '.yml', '.toml', '.csv', '.tsv')
EMAIL = re.compile(r'(?<![\w.%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![\w-])')
# Absolute paths of a person's computer: Windows drive paths, UNC, and Unix home folders. Repository-relative paths and
# URLs stay, and so does one that begins with a value (/media/${id}), which names nobody.
_STOP = r'"\'<>|*?\r\n\\/`'
_NAME = r'[^\s%s]' % _STOP                   # a letter of a folder's name
_NAMES = r'(?=%s{2})' % r'[^\s"\'<>|*?:\r\n\\/`+(){}\[\]^$]'
_REST = (r'(?:{n}+(?: {n}+){{0,2}}[\\/]+)*'      # folders, of which a name may have a space or two; then the file, also with spaces up to its ending
         r'(?:(?:[^{s}:,;()\[\]{{}}@]|\([^{s}:()@]{{0,20}}\)){{1,80}}\.[A-Za-z0-9]{{2,4}}(?![A-Za-z0-9])|[^\s{s},;)\]}}]*)').format(n=_NAME, s=_STOP)
_HOMES = r'/(?:(?:home|Users|root|mnt|Volumes|private/var|var/folders|tmp)/(?=[^\s${"\'`])|media/[^\s${/"\'`]+/(?=[^\s${"\'`]))'
_UNIX = r'(?<![\w:/.\\])(?:%s|~[\\/]+(?=[\w.]))' % _HOMES
# In code a backslash is written twice, and one alone before n, r or t is no folder: "A:\n".
_DRIVE = r'(?<![\w/\\])[A-Za-z]:(?:[\\/]{2,}|/|\\%s)' + _NAMES
_SHARE = r'(?<!\\)(?:\\{4}[A-Za-z0-9._-]{2,}\\\\|\\\\[A-Za-z0-9._-]{2,}\\(?!\\))' + _NAMES
_BOB = r'(?:(?:Users|Documents and Settings)[\\/]+%s+ [A-Z][\w-]*(?![\w\\/]))?' % _NAME      # C:\Users\Bob Smith, and nothing after it
FILE_LINKS = (r'(?i:file:/{2,3}(?:localhost/)?[^\s"\'<>`,;)\]}]+)', r'(?i:(?:[A-Za-z](?::|%3A))?%2F(?:home|Users)%2F[^\s"\'<>`&,;)\]}]+)')


def _paths(code):
    """What a path is in a text, or in the words and strings of code."""
    starts = '(?:%s|%s|%s)' % (_DRIVE % (r'(?![nrt0])' if code else ''), _SHARE, _UNIX)
    # Right after a quote it goes as far as the quote does, whatever is in its folders' names.
    quoted = r'(?:(?<=["\'`])%s|(?<=[rR]["\'])%s)' % (starts, _DRIVE % '')
    return re.compile(quoted), re.compile(starts + _BOB + _REST)


_PATHS = {code: _paths(code) for code in (False, True)}
# In what is neither, only where code names a file without quotes: url(/home/...).
_BARE_PATH = re.compile(r'(?<=[(=])(?:%s|%s)[^\s"\'<>`,;)\]}]*' % (_DRIVE % '', r'(?:/(?:home|Users|Volumes)/|~/)(?=[\w.])'))


def _quoted(text, code, found):
    """`text` without the paths a quote begins with, each up to where it is closed (or its line ends)."""
    out, at = [], 0
    for match in _PATHS[code][0].finditer(text):
        begins = match.start()
        if begins < at:
            continue
        quote = text[begins - 1]
        ends = re.compile((r'(?:\\.|[^\\\n%s])*' if code else r'[^\n%s]*') % quote).match(text, begins).end()
        out += [text[at:begins], PLACEHOLDER['path']]
        found['path'] = found.get('path', 0) + 1
        at = ends
    return ''.join(out) + text[at:]


SAFE_EMAILS = ('noreply@github.com', 'users.noreply.github.com', 'example.com', 'example.org', 'freevideo.invalid')


# Names many computers have as they are set up: they name nobody.
COMMON = ('root', 'user', 'admin', 'administrator', 'localhost', 'ubuntu', 'debian', 'fedora', 'linux', 'windows')


def this_computer():
    """Words that name this person or computer: user name, home folder name, computer name."""
    words = set()
    for value in (_safe(getpass.getuser), lambda: os.path.basename(os.path.expanduser('~')), platform.node,
                  lambda: os.environ.get('COMPUTERNAME', ''), lambda: os.environ.get('USERNAME', '')):
        word = _safe(value)
        if word and len(word) >= 3 and word.lower() not in COMMON:
            words.add(word)
    return words


def _safe(function):
    try:
        return function() if callable(function) else function
    except Exception:
        return ''


def _replace(text, pattern, kind, found, flags=0):
    def swap(match):
        if kind == 'email':
            name, _, domain = match.group(0).lower().partition('@')
            if any(safe in (domain, name + '@' + domain) or domain.endswith('.' + safe) for safe in SAFE_EMAILS):
                return match.group(0)
        found[kind] = found.get(kind, 0) + 1
        return PLACEHOLDER[kind]
    return re.sub(pattern, swap, text, flags=flags)


# An address anybody can open names whose it is, and is no use with anything else in it.
PUBLIC_LINK = re.compile(r'https://[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){0,7}(?!\.local|\.lan|\.home|\.internal)\.[A-Za-z]{2,24}/[^\s"\'<>`)]*')


def _name(text, pattern, kind, found, flags):
    """_replace, but not in the links."""
    out, at = [], 0
    for link in PUBLIC_LINK.finditer(text):
        out += [_replace(text[at:link.start()], pattern, kind, found, flags), link.group(0)]
        at = link.end()
    return ''.join(out) + _replace(text[at:], pattern, kind, found, flags)


# How a kind of file writes its comments; a kind not here is a text, all of it words.
# (The // that ends an expression written between two / , or stands in an address, begins no comment.)
_HASH, _SLASH, _MARKUP = r'#[^\n]*', r'/\*[\s\S]*?(?:\*/|\Z)|(?<![\\:])//[^\n]*', r'<!--[\s\S]*?(?:-->|\Z)'
COMMENTS = {**dict.fromkeys(('.py', '.pyi', '.toml', '.yaml', '.yml', '.cube'), _HASH), '.json': r'(?!)',
            **dict.fromkeys(('.js', '.mjs', '.cjs', '.jsx', '.ts', '.tsx', '.scss', '.glsl', '.wgsl', '.frag', '.vert', '.hlsl', '.metal'), _SLASH), '.css': r'/\*[\s\S]*?(?:\*/|\Z)',
            **dict.fromkeys(('.html', '.htm', '.vue', '.svg'), _MARKUP)}
STRINGS = (r'"""[\s\S]*?(?:"""|\Z)|\'\'\'[\s\S]*?(?:\'\'\'|\Z)'
           r'|"(?:\\[\s\S]|[^"\\\n])*(?:"|(?=\n)|\\?\Z)|\'(?:\\[\s\S]|[^\'\\\n])*(?:\'|(?=\n)|\\?\Z)')      # one left open ends with its line
SCRIPTS = re.compile(r'(<(?:script|style)\b[^<>]{0,2000}>)([\s\S]*?)(?=</(?:script|style)|\Z)', re.I)


def _parts(text, kind):
    """`text` of a file of this kind, in order: (piece, 'words' (a comment, a text), 'string', 'key' (a name in a .json),
    'list' (a string no person reads) or 'code')."""
    if kind not in COMMENTS:
        return [(text, 'words')]
    if kind in ('.yaml', '.yml'):
        return _yaml(text)
    if COMMENTS[kind] is _MARKUP:
        out, at = [], 0
        for found in SCRIPTS.finditer(text):
            out += _pieces(text[at:found.end(1)], kind) + _pieces(found.group(2), '.js')
            at = found.end()
        return out + _pieces(text[at:], kind)
    return _pieces(text, kind)


def _yaml(text):
    """In a .yaml only the name a line begins with is code; all else may be read, also the lines of a text over several."""
    out, block = [], None      # block: how far in the name of a text over several lines stands ("notes: |"), while in it
    for line in text.splitlines(keepends=True):
        begins = re.match(r'[ \t-]*', line).end()
        if block is not None and (not line.strip() or len(line) - len(line.lstrip()) > block):
            out.append((line, 'words'))
            continue
        block = begins if re.search(r'[:-][ \t]+[|>][+-]?\d?[+-]?[ \t]*(?:#[^\n]*)?$', line[-300:].rstrip('\r\n')) else None
        named = re.match(r'(?:"[^"\n]{0,200}"|\'[^\'\n]{0,200}\'|[^\s#:"\'][^:#\n]{0,200})(?=:(?:\s|\Z))', line[begins:begins + 300])
        at = begins + (named.end() if named else 0)
        out.append((line[:at], 'code'))
        for found in re.finditer(r'(?<!\w)"(?:\\[\s\S]|[^"\\])*(?:"|\\?\Z)|[^"]+|"', line[at:]):
            out.append((found.group(0), 'string' if len(found.group(0)) > 1 and found.group(0)[0] == '"' else 'words'))
    return out


def _pieces(text, kind):
    # What a person reads that stands in no quotes: between two tags, but for what a page fills in: {{ value }}.
    words = (r'(?:(?<=>)|(?<=\}\}))(?:[^<>{}]|\{(?!\{)|\}(?!\}))+(?=<|\{\{)' if COMMENTS[kind] is _MARKUP
             else r'(?<=>)[^<>{}=;()&|]+(?=<)' if kind in ('.jsx', '.tsx') else r'(?!)')
    strings = STRINGS + (r'|`(?:\\[\s\S]|[^`\\])*(?:`|\Z)' if COMMENTS[kind] is _SLASH else '')
    out, at = [], 0
    for found in re.finditer('(?P<words>%s|%s)|(?P<string>%s)' % (COMMENTS[kind], words, strings), text):
        out.append((text[at:found.start()], 'code'))
        named = kind == '.json' and re.match(r'\s*:', text[found.end():found.end() + 40])
        # Left open, it may be no string at all; and the words of a list written as one are not read by a person.
        code = found.lastgroup == 'string' and (len(found.group(0)) < 2 or found.group(0)[-1] not in '"\'`' or re.match(r'\s*\.split\(', text[found.end():found.end() + 40]))
        out.append((found.group(0), 'key' if named else 'list' if code else found.lastgroup))
        at = found.end()
    return out + [(text[at:], 'code')]


def _whole(word):
    return r'(?<![\w])' + re.escape(word) + r'(?![\w])'


def _own_words(files, public):
    """A test of whether a word is one the plugin itself uses, so that putting something else in its place would break it:
    a name in its code, in a .json, in the path of a file, or in `public` (its id). `files`: {path: text}."""
    said = ['\n'.join((*dir(builtins), *keyword.kwlist, *files, *public))]
    for name, text in files.items():
        for piece, what in _parts(text, PurePosixPath(name).suffix.lower()):
            if what in ('code', 'key', 'list'):
                said.append(piece)
            elif what == 'string':
                said += re.findall(r'\{[^{}]*\}', piece)      # code inside a string: f"{max(a, b)}", `${name}`
    said = '\n'.join(said)
    known = {}

    def own(word):
        if word not in known:
            known[word] = re.search(_whole(word), said, re.I) is not None
        return known[word]
    return own


def _sentence(piece):
    """A string a person reads, not one a program does (a filter, a shader, a path)."""
    return re.search(r'\s', piece.strip('"\'` \n')) is not None and not re.search(r'[;{}=<>()\[\]]', piece)


def _still_reads(kind, text, cleaned):
    """False when a .py or .json that could be read cannot be any more."""
    read = {'.py': ast.parse, '.json': json.loads}.get(kind)
    if read is None or cleaned == text:
        return True
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            read(text)
            try:
                read(cleaned)
            except (SyntaxError, ValueError):
                return False
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        pass
    return True


def not_public(words, public):
    """`words` without the accounts in `public` (ids such as ada/film-grain): whoever publishes is named there anyway."""
    accounts = {one.split('/', 1)[0].casefold() for one in public if isinstance(one, str) and '/' in one}
    return {word for word in words if word.casefold() not in accounts}


def clean_text(text, *, users=(), computers=(), works=(), bare=False, kind='.txt', own=lambda word: False):
    """(cleaned text, {kind: count}). kind: the file's ending; own(word): whether the plugin itself uses it (_own_words)."""
    found = {}
    for pattern in KEY_PATTERNS + (NAMED_QUOTED,) + ((NAMED_BARE,) if bare else ()):
        text = _replace(text, pattern, 'key', found)
    for pattern in FILE_LINKS:
        text = _replace(text, pattern, 'path', found)
    code = kind in COMMENTS and kind not in ('.yaml', '.yml')
    text = _quoted(text, code, found)
    if _PATHS[False][1].search(text):
        text = ''.join(_replace(piece, _PATHS[code][1] if part in ('words', 'string', 'list') or not code else _BARE_PATH, 'path', found)
                       for piece, part in (_parts(text, kind) if code else ((text, 'words'),)))
    text = _replace(text, EMAIL.pattern, 'email', found)
    names = []
    # Works first; then the longest, as a computer is often named after its user, and what is both is the user's name.
    said = lambda words: {w.strip() for w in words if isinstance(w, str) and len(w.strip()) >= 3}
    people = {**dict.fromkeys(said(computers), 'computer'), **dict.fromkeys(said(users), 'user')}
    for what, word in ([('work', word) for word in sorted(said(works), key=len, reverse=True)]
                       + [(people[word], word) for word in sorted(people, key=len, reverse=True)]):
        plain = what == 'work' and re.fullmatch(r'[A-Za-z]+', word)      # "Video": also a word like any other
        names.append((what, _whole(word), 0 if plain else re.I, plain or own(word)))
    if not any(re.search(pattern, text, flags) for _, pattern, flags, _ in names):
        return text, found
    out = []
    for piece, part in _parts(text, kind):
        read = _sentence(piece)      # as it was: what is put in place of a name has < and > itself
        for what, pattern, flags, ordinary in names if part in ('words', 'string') else ():
            # A // comment as long as that is more likely a script of one line, of which a part only looks like a comment.
            if part == 'words' and (len(piece) <= 300 or not piece.startswith('//')) or not ordinary or read:
                piece = _name(piece, pattern, what, found, flags)
        out.append(piece)
    return ''.join(out), found


def named_in(manifest):
    """Every text in a plugin description (plugin.json's content), as relative paths: the files it names are among them."""
    if isinstance(manifest, str):
        return {PurePosixPath(manifest.replace('\\', '/')).as_posix()}
    rows = manifest.values() if isinstance(manifest, dict) else manifest if isinstance(manifest, list) else ()
    return {name for row in rows for name in named_in(row)}


def _text(data):
    try:
        return data.decode('utf-8') if len(data) <= TEXT_LIMIT and b'\0' not in data else None
    except UnicodeDecodeError:
        return None


def key_line(name, data):
    """The first line (from 1) of a file that holds a key or a password, 0 for a file that is not text, None when there is none.
    Only where it is: what it says is never passed on."""
    text, bare = _text(data), PurePosixPath(name).suffix.lower() in BARE_IN
    patterns = KEY_PATTERNS + (() if text is None else (NAMED_QUOTED,) + ((NAMED_BARE,) if bare else ()))
    where = text if text is not None else data.decode('latin-1')
    found = [match.start() for match in (re.search(pattern, where) for pattern in patterns) if match]
    return None if not found else 0 if text is None else where.count('\n', 0, min(found)) + 1


def _usual(name):
    return PurePosixPath(name).suffix.lower() in ALLOWED or name == '.gitignore' or PLAIN_NAMES.fullmatch(PurePosixPath(name).name) is not None


def goes(name, declared=()):
    """Whether a file of this name is published, as far as its name says it; clean also reads what is in it."""
    return not NEVER.search(name) and (name in declared or _usual(name))


def missed(folder, links, declared=()):
    """Those of the links in a plugin's folder whose file, or folder, it would go out without."""
    return [name for name in links if goes(name, declared) or os.path.isdir(os.path.join(folder, name)) and not NEVER.search(name + '/')]


def clean(files, *, works=(), users=None, computers=None, declared=(), whole=(), public=(), written=(), account=''):
    """{"files": {path: bytes} to publish, "removed": {kind: n}, "dropped": [paths], "media": [paths], "refused": [paths of
    files the plugin needs that cannot be published], "secrets": [paths with a key in them]}. Publishing goes ahead only
    when refused and secrets are empty. declared: the paths plugin.json names (named_in); whole: files that go out byte for
    byte, since plugin_fonts has looked into them: here they are only searched for keys; public: ids that are public anyway
    (the plugin's own, the one it was made from); written: the files FreeVideo wrote itself, which name `account` (the id it goes out
    under) though nothing else of the plugin may yet."""
    if users is None or computers is None:
        words = this_computer()
        users = words if users is None else users
        computers = words if computers is None else computers
    users, computers = not_public(users, public), not_public(computers, public)
    theirs = not_public(users, [account]), not_public(computers, [account])
    out, removed, dropped, media, refused, secrets, unknown = {}, {}, [], [], [], [], []
    own = _own_words({path: text for path, text in ((path, _text(data)) for path, data in files.items()
                      if path not in whole and PurePosixPath(path).suffix.lower() not in MEDIA) if text is not None}, public)
    for path in sorted(files):
        name = PurePosixPath(path).as_posix()
        data, kind = files[path], PurePosixPath(name).suffix.lower()
        if NEVER.search(name):
            (refused if name in declared else dropped).append(name)
            continue
        if name not in declared and not _usual(name):
            unknown.append(name)
            continue
        if name in whole:
            if key_line(name, data) is not None:
                secrets.append(name)
            text = _text(data)
            try:
                if text is not None and plugin_media.bare_within(text)[1]:      # a licence with a photo in it
                    raise plugin_media.Unclear('a picture')
            except plugin_media.Unclear:
                refused.append(name)
                continue
            out[name] = data
            continue
        text = _text(data)
        if kind in MEDIA and text is None:
            if any(re.search(pattern, data.decode('latin-1')) for pattern in KEY_PATTERNS):
                secrets.append(name)
            try:
                bare = plugin_media.bare(name, data)
            except plugin_media.Unclear:       # never sent as it is: nobody could tell what it says
                refused.append(name)
                continue
            media.append(name)
            if bare != data:
                removed['metadata'] = removed.get('metadata', 0) + 1
            out[name] = bare
            continue
        if text is None:
            refused.append(name)
            continue
        try:
            text, held, noted = plugin_media.bare_within(text)
        except plugin_media.Unclear:
            refused.append(name)
            continue
        if held or kind == '.svg':
            media.append(name)
        if noted:
            removed['metadata'] = removed.get('metadata', 0) + noted
        names = theirs if name in written else (users, computers)
        cleaned, found = clean_text(text, users=names[0], computers=names[1], works=works, bare=kind in BARE_IN, kind=kind, own=own)
        if found.get('key'):
            secrets.append(name)
        elif not _still_reads(kind, text, cleaned):      # it would go out broken: the person takes the private part out
            refused.append(name)
            continue
        for what, n in found.items():
            removed[what] = removed.get(what, 0) + n
        out[name] = cleaned.encode('utf-8')
    code = '\n'.join(data.decode('utf-8') for name, data in out.items() if name.lower().endswith(CODE))
    for name in unknown:     # a kind that is not published: said when the plugin's code asks for it, else left out
        used = re.search(r'(?<![\w.-])' + re.escape(PurePosixPath(name).name) + r'(?![\w-])', code)
        (refused if used else dropped).append(name)
    return dict(files=out, removed={k: removed[k] for k in KINDS if k in removed}, dropped=sorted(dropped), media=media,
                refused=sorted(refused), secrets=secrets)
