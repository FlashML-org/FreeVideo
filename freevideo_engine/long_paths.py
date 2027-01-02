"""Installer filesystem paths; runtime aliases belong to a separate change.

Only absolute drive/UNC paths enter the Windows extended namespace. Keep the
ordinary spelling at configuration, UI and subprocess boundaries.
"""
import ntpath
import os
import functools
import re
import unicodedata
from functools import wraps
from pathlib import Path

from .system import windows as is_windows

PREFIX = '\\\\?\\'
UNC_PREFIX = PREFIX + 'UNC\\'
# launch_view marks with this the children of a runtime that starts from its short folder.
VIEW_ENV = 'FREEVIDEO_RUNTIME_VIEW'
_system_setting = None  # What Windows said for this process before long_path_process changed it.


def long_path_process():
    """Have Windows accept ordinary paths beyond 259 characters from this process.

    Windows decides this once, when a process starts, from the program's manifest
    and the system setting, and keeps the answer in the process. A runtime deeper
    than the limit starts from a short folder (runtime_alias), but its processes
    read the real location back from settings and from resolving paths. With the
    answer changed those paths open like any other, in the libraries as well.
    Returns whether Windows now says so.
    """
    global _system_setting
    if not is_windows():
        return False
    try:
        import ctypes
        ntdll = ctypes.WinDLL('ntdll')
        ntdll.RtlAreLongPathsEnabled.argtypes = []
        ntdll.RtlAreLongPathsEnabled.restype = ctypes.c_ubyte  # BOOLEAN, not Win32 BOOL
        ntdll.RtlGetCurrentPeb.argtypes = []
        ntdll.RtlGetCurrentPeb.restype = ctypes.c_void_p
        if _system_setting is None:
            _system_setting = bool(ntdll.RtlAreLongPathsEnabled())
        # PEB.BitField, bit 7: IsLongPathAwareProcess (Windows 10 1607 on; unused before).
        field = ctypes.c_ubyte.from_address(ntdll.RtlGetCurrentPeb() + 3)
        field.value |= 0x80
        return bool(ntdll.RtlAreLongPathsEnabled())
    except (AttributeError, OSError, ValueError, TypeError):
        return False


def system_setting():
    """What Windows said before long_path_process; None in a process that never called it."""
    return _system_setting


def long_paths_unavailable():
    """In a process started from a short folder: whether its real paths still cannot be opened."""
    return is_windows() and bool(os.environ.get(VIEW_ENV)) and not long_path_process()


def libraries_through_the_view():
    """Load a library named by its real path under the runtime through the short folder.

    Windows loads no library from an ordinary path beyond 259 characters, whatever the process
    accepts elsewhere, and resolving a library's path before loading it, as some packages do,
    gives exactly that in a process long_path_process has marked. The short folder names the
    same file; any other name is passed on as given.
    """
    import ctypes
    from . import launch_view
    view = launch_view.current()
    start = ctypes.CDLL.__init__
    if view is None or getattr(start, 'through_view', False):
        return

    def __init__(self, name, *arguments, **options):
        start(self, launch_view.value(name, view), *arguments, **options)
    __init__.through_view = True
    ctypes.CDLL.__init__ = __init__


def start_process():
    """For the package's import: every process accepts deep paths, for a model folder may be deeper than the engine and what
    one process downloads there another must find; one started from a runtime's short folder loads libraries through it."""
    if is_windows():
        long_path_process()
        if os.environ.get(VIEW_ENV):
            libraries_through_the_view()


def plain(path, *, windows=None):
    value = os.fspath(path)
    if not (is_windows() if windows is None else windows):
        return value
    if value[:len(UNC_PREFIX)].upper() == UNC_PREFIX.upper():
        return '\\\\' + value[len(UNC_PREFIX):]
    return value[len(PREFIX):] if value.startswith(PREFIX) else value


def extended(path, *, windows=None):
    value = os.fspath(path)
    if not (is_windows() if windows is None else windows):
        return value
    original = value
    explicit = value.startswith(PREFIX)
    value = plain(value, windows=True).replace('/', '\\')
    drive, tail = ntpath.splitdrive(value)
    unc = (drive.startswith('\\\\') and len(drive[2:].split('\\')) == 2
           and all(part and part not in ('.', '..') for part in drive[2:].split('\\')))
    disk = len(drive) == 2 and drive[0] in 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz' and drive[1] == ':' and tail.startswith('\\')
    if value.startswith(('\\\\.\\', '\\\\?\\')) or '\0' in value or (explicit and not (unc or disk)):
        raise ValueError('An absolute drive or UNC path is required')
    # Prefixing disables Win32 spelling rules. Keep those inputs in their
    # original namespace, including drive-relative and other relative paths.
    devices = {'CON', 'PRN', 'AUX', 'NUL', 'CONIN$', 'CONOUT$',
               *('COM' + n for n in '123456789¹²³'), *('LPT' + n for n in '123456789¹²³')}
    parts = value.split('\\')
    if not explicit and (not (unc or disk) or any(
            part not in ('', '.', '..') and (part.endswith(('.', ' ')) or
            part.split('.')[0].rstrip(' ').upper() in devices) for part in parts)):
        return original
    value = ntpath.normpath(value)
    return UNC_PREFIX + value[2:] if unc else PREFIX + value


def io_path(path, *, windows=None):
    """Normalize once at an I/O entry; descendants keep the extended prefix.

    Do not resolve an unprefixed Windows path: resolve itself accesses disk.
    Non-Windows callers retain pathlib's existing relative-path semantics.
    """
    path = Path(path)
    return Path(extended(path, windows=True)) if (is_windows() if windows is None else windows) else path


def resolved(path):
    return io_path(io_path(Path(path).absolute()).resolve())


def plain_data(value):
    """Configuration paths include absolute ledger keys as well as values."""
    if isinstance(value, str):
        return plain(value)
    if isinstance(value, dict):
        return {plain(k) if isinstance(k, str) else k: plain_data(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain_data(v) for v in value]
    if isinstance(value, tuple):
        return tuple(plain_data(v) for v in value)
    return value


def plain_text(value):
    """Also remove prefixes embedded in errors, including repr-escaped names."""
    value = str(value)
    if not is_windows():
        return value
    # Keep the UNC leading separators at the same escaping level, including
    # repr strings nested in JSON output. Only the namespace prefix changes.
    for escaping in (4, 2, 1):
        prefix = PREFIX.replace('\\', '\\' * escaping)
        unc = UNC_PREFIX.replace('\\', '\\' * escaping)
        replacement = '\\' * (2 * escaping)
        value = re.sub(re.escape(unc), lambda match: replacement, value, flags=re.IGNORECASE)
        value = value.replace(prefix, '')
    return value


def plain_error(error):
    """Best-effort, in-place Windows display cleanup; never replace the error.

    Exception subclasses may have read-only fields or arbitrary getters/setters.
    A failure to clean one field must not hide the original exception or prevent
    cleaning other fields and shared/cyclic cause/context chains.
    """
    def clean(value, active=None):
        if isinstance(value, str):
            return plain_text(value)
        if isinstance(value, Path):
            return type(value)(plain(value))
        if isinstance(value, (tuple, list)):
            active = set() if active is None else active
            if id(value) in active:
                return value
            active.add(id(value))
            try:
                items = [clean(item, active) for item in value]
                return tuple(items) if isinstance(value, tuple) else items
            finally:
                active.remove(id(value))
        return value

    try:
        if not is_windows():
            return error
        pending, seen = [error], set()
        while pending:
            current = pending.pop()
            if id(current) in seen:
                continue
            seen.add(id(current))
            for name in ('args', 'filename', 'filename2', 'strerror', '__notes__'):
                try:
                    value = getattr(current, name)
                    cleaned = clean(value)
                    if cleaned is not value:
                        setattr(current, name, cleaned)
                except BaseException:
                    pass  # Even an unusual setter must not replace the error.
            for name in ('__cause__', '__context__'):
                try:
                    link = getattr(current, name)
                    if link is not None:
                        pending.append(link)
                except BaseException:
                    pass
    except BaseException:
        pass
    return error


def plain_errors(function):
    """Keep filesystem namespace spelling out of exceptions at I/O boundaries."""
    @wraps(function)
    def call(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except (OSError, ValueError, RuntimeError) as error:
            plain_error(error)
            raise
    return call


def path_chars(path):
    """Windows budgets count UTF-16 code units (a non-BMP character uses two)."""
    return len(str(path).encode('utf-16-le', errors='surrogatepass')) // 2


# A local file written as a URL, as package managers print local wheels, find-links folders and build
# directories: file:///C:/Users/..., file://localhost/..., file://server/share/..., file:/C:/..., file:C:/...,
# with %-escapes (%20, a user name in UTF-8). It must start a path after "file:" ("file: name.txt" is prose).
FILE_URL = (r'''(?P<url>(?i:file):(?://(?P<host>[^/\s"'<>]*))?(?:/+|(?=[A-Za-z]:[\\/]))'''
            r'''[^"'<>;\r\n,\)\]}]*)''')

# A sentence the service writes about one field of a request starts with the field's place ("/media/references must be
# only pictures ..."), which is no file. Every part of it is one of these names or a number, so no word but these can be
# left, and one of the ways such a sentence goes on follows: a mounted folder ("/media/<user>") is still a path.
# web/error_panel.js and app/src/failure/advice.ts hold the same names; tests/test_report_field_names.py reads which
# ones are needed from the request shapes and the checks.
FIELD_NAMES = tuple('''
    abandon action active activity adapters add_trigger_words adjust after agent align allow allow_empty_prompt also anchor answer api approve args aside
    asked aspect at attach attachment attachments audio axis b base_revision base_steps beats before blend block_seconds blocking blur bottom builtin
    by bytes c1 c2 camera cancel canvas canvases capabilities caption captions card cards cascade cast catalog changes character characters chat
    client client_id clip clip_id clip_ids clips code color columns confirm confirmations connect content context contiguous continue continue_from
    continuity contrast copyOf count crop cues current cursor cuts cx cy data_base64 declined degrees delete deleted depth description detail digest direction
    director disconnect do document documents drama earlier early_steps edge edit editor editor_project enabled end end_sample episode error
    estimate_s estimate_seconds events expand exposure extend face facing fallback feather feet file file_names files fill first first_frame_reference
    flag flipX flipY font force_regenerate format fps frame frames framing freevideo freevideo_enhance from from_job gap gpu guide guides h hardness
    height hello highlights hue id ids image images imports inbox index inputs inspect invert items job jobs keep keep_dialogue_volume keep_inputs
    keep_source_audio key kind l label lan lang language last lay layer layer_id layers left level level_must level_set_aside library limit line
    lineHeight line_height lines link links list locate locked login loras margin mask mask_of material max_tokens media megapixels message metadata
    mid middle missing mode model music name near new next nh node noise note notes now nw objects offset op opacity operations ops order origin
    original_name original_text other outline output owner part part_prompts parts password patch path people picture pieces pixel_op place plan playhead
    plugin plugins port position poster prefix preset presets preview production project projects prompt prop proposal pts publishing purge q quality query
    question questions queue quiet r radius ran range rate ratio readme reason recipe recognition rect ref reference references refine_from
    refine_steps refs region release release_gpu_after reload remove rename replace reset reshoot_seconds restore resume revises revision revisions
    right rotate rotation run running sampling saturation save say scale scene scene_image schema scope screenplay script seconds seed segment
    segments selection sentence separate_first session sessions set setting settings shadow shadows shape sharpen sheet shelves shot shots showcase
    since single size skills snapshot sound source source_size sources speaker src stage start start_sample state status step_cache stop strength
    stroke stroke_width subject summary system t take takes takes_per_shot target target_seconds task temperature text text_height then thumbnail
    thumbs tier tint title to tolerance tool top total_seconds track transition transition_seconds try ttl_s turn two_pass type types u until
    upscale_factor upscale_to upto url use v v1 value version via vibrance video video_model vignette visible voice voice_only w wait weight what
    which whitebox who why width words work works wrote ws x y zoom
'''.split())
_FIELD = r'/(?:%s)(?:/(?:\d{1,4}|%s))*' % (('|'.join(FIELD_NAMES),) * 2)
# An error's own text names the field twice: "/seed: /seed must be ...".
REQUEST_FIELD = _FIELD + r'(?:: ' + _FIELD + r')? (?:must (?:be|contain|name|use)|needs (?:an?|action,)|has unsupported) '

# What the system says of a file that failed, at the end of the line that names it. The words go with the path, as a
# folder may be named anything; which of these it was stays, as a fixed word of ours.
FILE_REASONS = (
    ('no_permission', r'Permission denied|Access is denied|Operation not permitted'),
    ('not_found', r'No such file or directory|cannot find the (?:file|path)(?: specified)?|does not exist'),
    ('disk_full', r'No space left on device|not enough (?:disk )?space(?: on the disk)?'),
    ('read_only', r'Read-only file system|is write[- ]protected'),
    ('in_use', r'being used by another process|Text file busy|Device or resource busy'),
    ('name_too_long', r'File ?name too long|filename or extension is too long'),
    ('not_writable', r'(?:is )?not writable'),
    ('read_failed', r'Input/output error|I/O device error'),
)
FILE_REASON_AT_END = re.compile(r'(?:^|[\s:(])(?:%s)[.)]*\s*$' % '|'.join('(?P<%s>%s)' % row for row in FILE_REASONS), re.IGNORECASE)


def file_reason(removed):
    """`` (no_permission)`` for a removed path that ends with what the system said of the file; else nothing."""
    found = FILE_REASON_AT_END.search(removed[-120:])
    return ' (%s)' % found.lastgroup if found else ''


ABSOLUTE_PATH = re.compile(
    # The preceding character guard prevents URL slashes from being treated
    # as local paths while still matching a drive path after prose such as
    # ``at C:\\Users\\...`` or a quoted traceback location.  A slash followed by
    # whitespace is prose (``8.0 / SM80``), not the start of a path.
    # Consume explicit relative paths too, spaces included, so an interior
    # slash (after e.g. a hyphen) cannot subsequently be mistaken for an
    # absolute path. Only our own ``./setup.sh`` command stays as written.
    # A file URL comes first, with its own guard (a word or a URL's slash before "file" stops it, so
    # "uri:file:///..." counts and "https://host/file:x" stays a URL): its slashes are a path, which the
    # guard below would otherwise leave as a URL's.
    # An absolute path may follow a colon with no space ("Error:C:\Users\...", "error:/home/..."): a URL's
    # "://" never starts one, as a slash before a slash or right after one is no path, and after a colon
    # a single slash starts one only before a letter or "_" ("fe80::/10" stays).
    r'''(?<![A-Za-z0-9_/])''' + FILE_URL + r'''|'''
    r'''(?<![A-Za-z0-9_:/])(?:(?P<command>\./setup\.sh(?![\w/\\-]|\.\w))|\.{1,2}/[^"'<>;\r\n,\)\]}]*)|'''
    r'''(?<![A-Za-z0-9_/])(?:(?:[A-Za-z]:[\\/])|(?:\\\\[^\\/\s"'<>]+[\\/])|(?<!:)(?!''' + REQUEST_FIELD + r''')/(?![/\s])|(?<=:)/(?=[^\W\d]))'''
    r'''[^"'<>;\r\n,\)\]}]*''')

# Folders whose folders are users' own, at any depth (C:\Users, /home, /var/home, /mnt/c/Users,
# /System/Volumes/Data/Users, roaming profile and home shares).
USER_FOLDER_PARENTS = frozenset(('users', 'home', 'homes', 'documents and settings', 'profiles', 'profiles$',
                                 'users$', 'home$', 'homes$'))
# \\server\share\name: the folder right under a share is often a user's own (a roaming profile, a
# redirected or home folder), and so is a share itself (\\nas\bob, \\server\bob$). The \\?\ and
# \\?\UNC\ prefixes count as their plain spelling.
_SHARE_FOLDER = re.compile(r'^[\\/]{2}[^\\/]+[\\/]+[^\\/]+(?:[\\/]+[^\\/]+)?$')
_EXTENDED = re.compile(r'(?i)^[\\/]{2}[?.][\\/](?:unc[\\/])?')


def ends_at_user_folder(value):
    """Whether a path's last part is (or may be) a user's own folder, whose name is the user's."""
    text = str(value).rstrip('\\/')
    unc = re.match(r'(?i)^[\\/]{2}[?.][\\/]unc[\\/]', text)
    # A function, not a replacement string: there "\\\\" would come out as one backslash.
    text = _EXTENDED.sub(lambda found: '\\\\' if unc else '', text)
    parts = re.split(r'[\\/]+', text)
    return (len(parts) >= 2 and parts[-2].lower() in USER_FOLDER_PARENTS) or bool(_SHARE_FOLDER.match(text))


def path_placeholder(value):
    """``<PATH>/`` and the last component: no usernames, drives, shares or parent directories."""
    normalized = str(value).rstrip('\\/')
    if ends_at_user_folder(normalized):
        return '<PATH>'
    name = re.split(r'[\\/]', normalized)[-1]
    return '<PATH>/' + media_in_component(name) if name else '<PATH>'


# A picture, clip or sound a person names (a reference, an input, a work's title): the report keeps the kind of file and
# the reason, not the name. The files FreeVideo writes itself keep theirs.
MEDIA_EXTENSIONS = (r'(?:png|jpe?g|webp|gif|bmp|tiff?|heic|heif|avif|mp4|m4v|mov|mkv|webm|avi|flv|wmv|wav|mp3|flac|m4a|aac|ogg|opus)')
MEDIA_NAME = re.compile(r'(?is)^(.*?)(\.' + MEDIA_EXTENSIONS + r')$')
OWN_MEDIA_STEM = re.compile(r'(?i)(?:video|first|last|preview|audio|output|frame[_-]?\d+|reference-\d{2}|part-\d+)')


def media_name(name):
    """`<FILE>.png` for a picture, clip or sound file name that is not one of FreeVideo's own; any other name as it is."""
    found = MEDIA_NAME.match(name)
    if not found or not found.group(1) or OWN_MEDIA_STEM.fullmatch(found.group(1)):
        return name
    return '<FILE>' + found.group(2)


def media_in_component(name):
    """A path's last part: spaces count in a path, so the rest of the line may follow the file name (`a b.png failed`)."""
    found = re.match(r'(?is)^(.*?)(\.' + MEDIA_EXTENSIONS + r')(?![\w-])(.*)$', name)
    if not found or not found.group(1):
        return name
    return media_name(found.group(1) + found.group(2)) + found.group(3)


def file_url_path(url):
    """The local path a file URL names, %-escapes decoded (an unreadable escape stays as it is)."""
    from urllib.parse import unquote
    rest = re.sub(r'(?i)^file:', '', url)
    if rest.startswith('//'):
        rest = rest[2:]
        host, slash, rest = rest.partition('/')
        rest = slash + rest if host.lower() in ('', 'localhost') else '//' + host + '/' + rest
    rest = unquote(rest, errors='replace')
    # file:///C:/x is the drive path C:/x.
    return rest[1:] if re.match(r'/[A-Za-z]:[\\/]', rest) else rest


def path_match(match):
    """Replacement for an ``ABSOLUTE_PATH`` match. Spaces, UNC shares and ``\\\\?\\`` prefixes count."""
    value = match.group(0)
    if match.groupdict().get('url') is not None:
        return path_placeholder(file_url_path(value))
    if match.group('command') is not None:
        return value
    # Text is often redacted again (a worker's log inside a report, the
    # launcher terminal).  The ``/name`` after an earlier ``<PATH>`` is that
    # pass's own output, unless it still has a directory in it.
    if match.string.endswith('<PATH>', 0, match.start()) and not re.search(r'[\\/]', value[1:].rstrip('\\/')):
        return value
    return path_placeholder(value)


# Report text: an email address on its own (not the user part of a URL, removed as such) and an
# authorization value of any kind, as a header, a query, JSON (also with escaped quotes) or a Python repr
# writes it. A quoted value goes to its closing quote. After a known scheme ("Bearer", "token", "Digest" ...) only its credentials
# go, a single word or a list of name=value pairs, so the reason after them stays ("... timed out"); any
# other value goes to the end of its line. Replace with ``\1\2\3`` and the placeholder.
# "icon@2x.png" is a file name and "git@host:org/repo" a repository, not an address.
EMAIL = re.compile(r'(?<![\w.+%-])(?!git@)[\w.+%-]+@(?!\d+x\.)[\w-]+(?:\.[\w-]+)*\.[^\W\d_]{2,}(?![^\W\d_])')
_AUTH_PARAM = r'''[\w-]+=(?:"[^"\r\n]*"|[^\s,"]*)'''
AUTHORIZATION = re.compile(
    r'''(?i)(\b(?:proxy-)?authori[sz]ation(?:\\?['"][ \t]*[:=,]|[ \t]*[:=])[ \t]*)'''
    r'''(?:(\\?['"])(?:(?!\2)[^\r\n])+'''
    r'''|((?:bearer|basic|digest|token|negotiate|ntlm|oauth|hawk|aws4-hmac-sha256|apikey|kerberos|mutual|scram-sha-\d+)[ \t]+)'''
    r'''(?:''' + _AUTH_PARAM + r'''(?:[ \t]*,[ \t]*''' + _AUTH_PARAM + r''')*|[^\s,;'"]+)'''
    r'''|[^\r\n'"][^\r\n]*)''')


# The same kinds of name in report text: a file name in quotes, one standing alone, ComfyUI's list of the files it knows
# when a value is not among them, and its "Invalid image file: <name>".
# A list is taken from "[" to the next "]" on its line and then looked into: one pattern that does both at once takes
# the cube of the length of a long line with many "[" and no "]" (web/error_panel.js does the same).
BRACKETED = re.compile(r'\[[^\]\n]*\]?')
LISTED_MEDIA = re.compile(r'\.' + MEDIA_EXTENSIONS + r'''(?i:)['"]''', re.I)
INVALID_MEDIA_FILE = re.compile(r'(?i)(\bInvalid (?:image|audio|video|media|input) file: )[^\n]+')
# A quote ends a name only as itself: "Bob's cat.png" and 'Bob's cat.png' are one name. web/error_panel.js has the same
# pairs; the typographic ones are what translated messages put around a name.
_QUOTES = (('"', '"', r'[^"\n<>]'), ("'", "'", r"(?:[^'\n<>]|(?<=\w)'(?=\w))"), ('`', '`', r'[^`\n<>]'),
           ('“', '”', r'[^“”\n<>]'), ('‘', '’', r'[^‘\n<>]'), ('«', '»', r'[^«»\n<>]'), ('„', '[“”]', r'[^„“”\n<>]'),
           ('「', '」', r'[^「」\n<>]'), ('『', '』', r'[^『』\n<>]'), ('《', '》', r'[^《》\n<>]'), ('＂', '＂', r'[^＂\n<>]'))
QUOTED_MEDIA_NAMES = tuple(re.compile('(?P<open>' + opening + r'\s?)(?P<stem>' + inside + r'{1,200}?)(?P<ext>\.' + MEDIA_EXTENSIONS
                                      + r')(?P<close>\s?' + closing + ')', re.I) for opening, closing, inside in _QUOTES)
# The sentences FreeVideo itself writes around a name (agent/media.py, agent/jobs.py, agent/comfy.py): the name is
# everything between the fixed words, spaces and all.
_NOT_ABSOLUTE = r'(?![/\\<]|[A-Za-z]:|\.{1,2}[/\\])'
MEDIA_AFTER_SENTENCE = re.compile(
    r'(?P<lead>\b(?:No such media file|Upload the media file first|Local file not found|Not a relative path|'
    r'Path leaves the folder|File not found): )' + _NOT_ABSOLUTE
    + r'(?P<stem>[^"\n<>:]{1,300}?)(?P<ext>\.(?i:' + MEDIA_EXTENSIONS + r'))(?=[ \t]*(?:$|["\'}\]),;]))', re.M)
MEDIA_CANNOT_READ = re.compile(r'(?P<lead>\bCannot read (?:image )?)(?P<stem>[^"\n<>/\\]{1,200}?)(?P<ext>\.(?i:'
                               + MEDIA_EXTENSIONS + r'))(?=:)')
# What a log writes before its sentence: a time, a level.
_LINE_START = (r'(?:\[?(?:\d{4}-\d\d-\d\d[ T])?\d\d:\d\d:\d\d(?:[.,]\d{1,9})?Z?\]? )?'
               r'(?:\[?(?:DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL)\]?:? )?')
MEDIA_BEFORE_SENTENCE = re.compile(
    r'(?P<lead>(?:^[ \t]*|(?<=["\']))' + _LINE_START + r'(?:(?:[A-Za-z_][\w.]*(?:Error|Exception)|Error|ERROR|invalid_media): )*)'
    r'(?P<stem>[^"\n<>/\\]{1,200}?)(?P<ext>\.(?i:' + MEDIA_EXTENSIONS + r'))'
    r'(?= (?:has no (?:video|audio) stream|contains no frames|is not an? (?:image|video|audio) file)\b)', re.M)
# The upload's refusal of a file type (web/media_upload.js), in every language the page has: the name is the person's
# whatever its type, which stays.
_REFUSED_LEAD = (r'FreeVideo (?:cannot use \\?"|kann „|no puede usar (?:\\?"|“)|ne peut pas utiliser «\s?|non può usare “|nie może użyć pliku „|tidak dapat menggunakan “|'
                 r'не может использовать «|не може використати «|“)|O FreeVideo não pode usar (?:\\?"|“)|无法使用“|無法使用「')
_REFUSED_END = (r'(?:\\?"|”): (?:this file type|este tipo)|“ nicht verwenden|\s?»\s?: ce type|”: (?:questo tipo|jenis|ten typ)|»: (?:этот|цей) тип|'
                r'” dosyasını|”：不支持|」：不支援')
MEDIA_REFUSED = re.compile('(?P<lead>' + _REFUSED_LEAD + r')(?P<name>[^\n]{1,300}?)(?=' + _REFUSED_END + ')')


def _refused_name(match):
    kind = re.search(r'\.[A-Za-z0-9]{1,10}$', match.group('name'))
    return match.group('lead') + '<FILE>' + (kind.group(0) if kind else '')


# A file under folders, as ComfyUI names one in its input folder (a/b.mp4): the folders are the person's too. Read one
# run of path characters at a time, so a long unbroken blob costs no more than its length.
PATH_TOKEN = re.compile(r'[^\s"`<>:|*?\[\]{},;=]+')
LAST_MEDIA = re.compile(r'(?is).*\.' + MEDIA_EXTENSIONS + r'(?![\w-])')


# Where an absolute or ./ path begins. What follows it on its line may be the rest of it (a folder with a space).
PATH_START = re.compile(r"""(?<![^\s"'`(=:\[])(?:[\\/](?![\s/])|\.{1,2}[\\/])|(?<![A-Za-z])[A-Za-z]:[\\/]|\\\\|<PATH""")


def named_file_in_folder(path):
    # Whether the last part of a path is a name with an extension. Read from the end: as one pattern it took the
    # square of a long folder name.
    slash, dot = max(path.rfind('/'), path.rfind('\\')), path.rfind('.')
    return 0 <= slash < dot and re.fullmatch(r'\w+', path[dot + 1:]) is not None and path[slash + 1:dot].strip('.') != ''


def path_begun_before(text):
    """Whether such a path begins between the last line break or quote before a place and that place. For places asked
    in rising order: the text is read once, where a fresh search per place took the square of a line with many paths."""
    breaks = re.finditer(r'[\n"]', text)
    upcoming, start, found, searched = next(breaks, None), 0, None, False

    def before(at):
        nonlocal upcoming, start, found, searched
        while upcoming and upcoming.start() < at:
            start, upcoming = upcoming.end(), next(breaks, None)
        if not searched or (found and found.start() < start):
            found, searched = PATH_START.search(text, start), True
        return found is not None and found.end() <= at
    return before


def _relative_media(match, begun_before):
    token = match.group(0).lstrip("('")
    lead = match.group(0)[:len(match.group(0)) - len(token)]
    # An absolute path, ./ and ../ and what follows <PATH> belong to the rules for paths.
    if ('/' not in token and '\\' not in token) or token.startswith(('/', '\\', './', '../', '.\\', '..\\')) \
            or match.string.endswith('>', 0, match.start()):
        return match.group(0)
    found = LAST_MEDIA.match(token)
    if not found or not named_file_in_folder(found.group(0)):
        return match.group(0)
    if begun_before(match.start()):
        return match.group(0)
    return lead + _whole_name(found.group(0)) + token[found.end():]


# Symbols and emoji a name may be made of, as code points (flags, skin tones, joiners, (c) (R) TM, !! and the like). web/error_panel.js
# lists the same ones: tests/report_media_cases.json holds the cases both must give the same answer for.
SYMBOL_CHARS = '\u00a9\u00ae\u200d\u203c\u2049\u2122\u2139\u2190-\u2bff\u3030\u303d\u3297\u3299\ufe0f\U0001f000-\U0001faff'
# The combining marks of a file name (the "e" and the accent a Mac stores apart, Vietnamese, Hindi, Thai): `re` has no \p{M}.

@functools.cache
def bare_media_name():
    """The pattern for a name standing alone, built on the first report (the marks take about 30 ms to list)."""
    marks = ''.join(chr(code) for code in range(0x300, 0x1F000) if unicodedata.category(chr(code)).startswith('M')) + '\U000e0100-\U000e01ef'
    # Pictures a name may be made of (emoji, symbols, joiners): the same ranges as web/error_panel.js's \p{Extended_Pictographic}.
    marks += SYMBOL_CHARS
    # A copy's number after a space ("photo (1).jpg", "a (b).png") is part of the name.
    # The second branch takes the rest of a run that holds no name, so no later place in it is tried again.
    return re.compile(r"""(?<![\w""" + marks + r"""<>/\\.@-])(?:(?P<stem>[\w""" + marks + r"""%+~,-][\w""" + marks + r"""%+~,.()-]*(?: \([^()\n]{1,40}\))?)(?P<ext>\.""" + MEDIA_EXTENSIONS + r""")(?![\w""" + marks + r"""-])|[\w""" + marks + r"""%+~,-][\w""" + marks + r"""%+~,.()-]*)""", re.I)


def _whole_name(name):
    """What stands for a name that may have folders: FreeVideo's own file keeps its name, not the folders."""
    base = re.split(r'[\\/]', name)[-1]
    shown = media_name(base)
    return '<PATH>/' + base if base != name and shown == base else shown


def media_references_removed(text):
    """The names FreeVideo's own sentences and subfolder paths carry, whole. Runs before the rules for absolute paths,
    which would otherwise take the slash of `婚礼/a.png` and leave the folder's name."""
    named = lambda m: m.group('lead') + _whole_name(m.group('stem') + m.group('ext'))
    for pattern in (MEDIA_AFTER_SENTENCE, MEDIA_CANNOT_READ, MEDIA_BEFORE_SENTENCE):
        text = pattern.sub(named, text)
    text = MEDIA_REFUSED.sub(_refused_name, text)

    def quoted(m):
        name = m.group('stem') + m.group('ext')
        # The rules for paths end one at a quote mark, so one inside a quoted path would leave the rest of a name.
        if m.group('open').startswith("'") and "'" in name and re.match(r'[\\/]|[A-Za-z]:[\\/]|\.{1,2}[\\/]', name):
            return m.group('open') + path_placeholder(name) + m.group('close')
        if not re.search(r'[\\/]', name) or re.match(r'[\\/<]|[A-Za-z][\w+.-]*:|\.{1,2}[\\/]', name):
            return m.group(0)
        return m.group('open') + _whole_name(name) + m.group('close')
    for pattern in QUOTED_MEDIA_NAMES:
        text = pattern.sub(quoted, text)
    begun_before = path_begun_before(text)
    return PATH_TOKEN.sub(lambda match: _relative_media(match, begun_before), text)


def file_lists_removed(text):
    return BRACKETED.sub(lambda m: '[<FILES REMOVED>]' if m.group(0).endswith(']') and LISTED_MEDIA.search(m.group(0))
                         else m.group(0), text)


def bare_names_removed(text):
    if '.' not in text:         # no name without its kind: the pattern, slow to build, is not asked
        return text
    return bare_media_name().sub(lambda m: media_name(m.group('stem') + m.group('ext')) if m.group('ext') else m.group(0), text)


def media_names_removed(text):
    """Report text with the names of the pictures, clips and sounds in it replaced by `<FILE>` and their kind."""
    text = media_references_removed(text)
    text = file_lists_removed(text)
    text = INVALID_MEDIA_FILE.sub(r'\1<FILE>', text)
    for pattern in QUOTED_MEDIA_NAMES:
        text = pattern.sub(lambda m: m.group('open') + media_name(m.group('stem') + m.group('ext')) + m.group('close'), text)
    return bare_names_removed(text)
