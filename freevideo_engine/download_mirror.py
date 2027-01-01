"""The address a person has model files fetched from first.

Kept in download-settings.json beside the chosen source, as the first part of an address in the layout of Hugging Face:
<address>/<owner>/<repository>/resolve/<revision>/<file>, which HF_ENDPOINT means as well. It is asked before the usual sources, and
these go on where it does not answer or its file is another one: every file is checked by size and SHA-256 as from any source. Without an
address nothing here does anything.

No sign-in is ever sent to it. Updates, the environment and plugins do not use it.
"""
import ipaddress
import json
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

KEY = 'mirror'                                  # in the settings file, and this source's name everywhere
VARIABLE = 'FREEVIDEO_MODEL_MIRROR'             # the address, for the process that fetches one file (model_transfer.worker_environment)
LAYOUTS = ('https://huggingface.co/', 'https://hf-mirror.com/')
LONGEST = 2000
FILE = 'download-mirror.json'                  # beside the settings: what became of it the last time it was asked, and every address there was
LABEL, MOST = '<custom address>', 50
AWAY = ('could not connect', 'could not resolve') + tuple('curl-%d' % code for code in (5, 6, 7, 28, 35, 60))
OTHER = ('integrity-mismatch', 'incomplete-answer', 'unexpected-transfer-size', 'valueerror')


class Refused(ValueError):
    """`reason`: 'not_an_address', 'needs_https' or 'more_than_an_address' (a name and password, a question mark or a hash)."""
    def __init__(self, reason, words):
        super().__init__(words)
        self.reason = reason


def _here(host):
    """Whether `host` is this computer or one in its own network."""
    if host.endswith(('.localhost', '.local')) or re.fullmatch('[a-z][a-z0-9-]*', host):      # a name alone is none of the internet's
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return not (address.is_global or address.is_multicast or address.is_unspecified)


def checked(text):
    """The address as it is kept, without the slashes at its end; '' for none. Raises Refused."""
    text = (text or '').strip().rstrip('/')
    if not text:
        return ''
    if len(text) > LONGEST or not text.isprintable() or any(c.isspace() or c in '\\"<>' for c in text):
        raise Refused('not_an_address', 'This is not an address')
    try:
        parts = urlsplit(text)
        host, _ = parts.hostname, parts.port
    except ValueError:
        host = None
    if not host or parts.scheme not in ('http', 'https'):
        raise Refused('not_an_address', 'This is not an address')
    if '@' in parts.netloc or '?' in text or '#' in text:
        raise Refused('more_than_an_address', 'Leave out the name, the password and everything from a question mark or a hash on')
    if parts.scheme == 'http' and not _here(host):
        raise Refused('needs_https', 'Only an address in your own network may begin with http')
    return text


def address(settings):
    """The address in what download_settings.read gave; '' for none. What a person could not have set counts as none."""
    try:
        value = settings.get(KEY)
        return checked(value) if isinstance(value, str) else ''
    except ValueError:
        return ''


def of(network):
    """The address for a download with this plan; '' where there is none or only the official source may be asked."""
    path = network.get('download_settings_path')
    if not path or network.get('mode') == 'official':
        return ''
    from . import download_settings, shared_file
    return address(download_settings.read(path, shared_file.TRIES))


def chosen(settings):
    """The source a person wants asked first: their own address, else the one they picked ('auto' for none)."""
    return KEY if address(settings) else settings.get('source')


def moved(base, url):
    """`url`, a file at Hugging Face, as it is at `base`; None for any other address."""
    layout = next((one for one in LAYOUTS if url.startswith(one)), None)
    rest = url[len(layout):] if layout else ''
    return base + '/' + rest if base and '/resolve/' in rest else None


def first(network, row, rows):
    """`rows`, the [(source, address)] of one file, with the person's own address before them."""
    if row.get('official_only'):
        return rows
    base = of(network)
    found = next(filter(None, (moved(base, url) for _, url in rows)), None) if base else None
    return [(KEY, found), *rows] if found else rows


def heard(network, row):
    """An event of a download from this address: how it ended is kept for the page, which says it under the address."""
    if row.get('source') != KEY or row.get('action') not in ('verified', 'fallback', 'failed'):
        return
    from .network import connection_failure
    reason = str(row.get('reason') or '').lower()
    said = '' if row['action'] == 'verified' else 'other_file' if reason in OTHER else 'away' if reason in AWAY or connection_failure(reason) else None
    if said is not None:                        # None: it has not got this file, or was left for another reason; that is nothing to say
        keep(Path(network['download_settings_path']).parent, said)


def _kept(root):
    from .long_paths import io_path
    try:
        value = json.loads(io_path(Path(root) / FILE).read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def keep(root, said, addresses=()):
    """`addresses`: ones to remember, so that an old log that names one of them is read without it too (hide)."""
    from .monitoring import save
    value = _kept(root)
    been = value.get('been') if isinstance(value.get('been'), list) else []
    been = list(dict.fromkeys(one for one in (*been, *addresses) if isinstance(one, str) and one))[-MOST:]
    if said or value or been:
        save(Path(root) / FILE, dict(said=said, at=time.time(), been=been))


def last(root):
    """'away' (it could not be reached), 'other_file' (its file was not the one in the list) or '' (nothing to say)."""
    said = _kept(root).get('said')
    return said if said in ('away', 'other_file') else ''


_roots, _read = set(), {}           # the installations whose settings this process has read; what is to be hidden for each


def _words(address):
    """[(pattern, label)] for one address: whole, its host in any spelling, and its path where a failure names that alone."""
    try:
        parts = urlsplit(address)
        host, port = parts.hostname, parts.port
    except ValueError:
        return []
    if not host:
        return []
    found = [(re.escape(address), LABEL)]
    path = parts.path.rstrip('/')
    if path:
        found.append((r'(?<=url: )' + re.escape(path) + r'(?![\w-])', '/<path>'))
    try:
        local = ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = host == 'localhost'
    if not local:                   # this computer's own name says nothing of anybody
        names = {host}
        try:
            names.add(host.encode('idna').decode('ascii'))
            names.add(host.encode('ascii').decode('idna'))
        except UnicodeError:
            pass
        found += [(r'(?<![\w.-])' + re.escape(name) + r'(?![\w-]|\.\w)', '<custom host>') for name in names]
    return found


def hidden():
    """[(compiled pattern, label)] of every address a person has or had here: no report, log or message that leaves may hold one."""
    from .long_paths import io_path
    from .paths import data_root
    roots = set(_roots)
    try:
        roots.add(str(data_root()))
    except (OSError, ValueError):
        pass
    found = []
    for root in sorted(roots):
        files = [Path(root) / name for name in ('download-settings.json', FILE)]
        marks = []
        for file in files:
            try:
                state = io_path(file).stat()
                marks.append((state.st_mtime_ns, state.st_size, state.st_ino))
            except OSError:
                marks.append(None)
        if _read.get(root, (None,))[0] != marks:
            addresses = []
            for file, key in zip(files, (KEY, 'been')):
                try:
                    value = json.loads(io_path(file).read_text(encoding='utf-8'))[key]
                    addresses += [one for one in (value if isinstance(value, list) else [value]) if isinstance(one, str) and one]
                except (OSError, ValueError, KeyError, TypeError):
                    pass
            words = [pair for one in sorted(set(addresses), key=len, reverse=True) for pair in _words(one)]
            _read[root] = marks, [(re.compile(pattern, re.I), label) for pattern, label in words]
        found += _read[root][1]
    return found
