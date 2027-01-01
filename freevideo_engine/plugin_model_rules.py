"""What a plugin's plugin.json may say about its model files ("models", interface 2): read the same way by FreeVideo and by the
registry that lists the plugin. Nothing here fetches or keeps a file (plugin_models does)."""
from __future__ import annotations

import ipaddress
import json
import re

FILE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,120}')
HOSTS_FORBIDDEN = ('localhost',)
NAME = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}')
SHA256 = re.compile(r'[0-9a-f]{64}')
DATA = ('.safetensors', '.onnx', '.gguf', '.json', '.txt', '.yaml', '.yml', '.model', '.vocab', '.merges',
        '.ttf', '.otf', '.ttc', '.cube')   # hold data only
CODE = ('.pt', '.pth', '.ckpt', '.bin', '.pkl', '.pickle')     # opening one can run code: not in the plugin list
RESERVED = re.compile(r'(?i)(?:con|prn|aux|nul|com\d|lpt\d)(?:\..*)?')      # not a file's name on Windows
MIRROR = ('modelscope.cn', 'www.modelscope.cn')
REACHED = ('huggingface.co', 'hf-mirror.com', *MIRROR)     # an address FreeVideo also reaches from mainland China
MODELS, FILES, DEPTH = 100, 1000, 3      # far above any real model: only a wrong list is stopped
BYTES = 2 * 2 ** 40


def check_url(value):
    from urllib.parse import urlparse
    parts = urlparse(value) if isinstance(value, str) else None
    if parts is None or parts.scheme != 'https' or not parts.hostname or parts.username or parts.password \
            or parts.hostname in HOSTS_FORBIDDEN or len(value) > 500:
        raise ValueError('an address must be https')
    return value


def _file_problem(row):
    if not isinstance(row, dict) or set(row) - {'file', 'url', 'mirror', 'sha256', 'bytes'}:
        return 'a file has file, url, sha256, bytes and, if there is one, mirror'
    name = row.get('file')
    parts = name.split('/') if isinstance(name, str) else []
    if not parts or len(parts) > DEPTH or not all(FILE.fullmatch(part) and not part.endswith('.')
                                                  and not RESERVED.fullmatch(part) for part in parts):
        return 'file is a name such as "model.safetensors" or "vae/config.json"'
    if not name.lower().endswith(DATA + CODE):
        return '%s: a model file is one of %s' % (name, ' '.join(DATA))
    for key in ('url', 'mirror') if row.get('mirror') is not None else ('url',):
        try:
            address(row.get(key))
        except ValueError:
            return '%s: %s must be an https address of a public site' % (name, key)
    if row.get('mirror') is not None and _host(row['mirror']) not in MIRROR:
        return '%s: mirror is the file\'s ModelScope address' % name
    if not isinstance(row.get('sha256'), str) or not SHA256.fullmatch(row['sha256']):
        return '%s: sha256 is the file\'s SHA-256 in lower-case hex' % name
    if type(row.get('bytes')) is not int or not 0 < row['bytes'] < BYTES:
        return '%s: bytes is the file\'s size' % name
    return None


def problem(value, nodes=None):
    """None when `value` is a usable "models"; else the sentence why not. `nodes`: the plugin's node names, when known."""
    if value is None:
        return None
    if not isinstance(value, list) or not 0 < len(value) <= MODELS:
        return 'models is a list of 1 to %d models' % MODELS
    names, sizes = set(), {}
    for model in value:
        if not isinstance(model, dict) or set(model) - {'name', 'licence', 'nodes', 'when', 'files'}:
            return 'a model has name, licence, files and, if needed, nodes and when'
        name = model.get('name')
        if not isinstance(name, str) or not NAME.fullmatch(name) or RESERVED.fullmatch(name) or name in names:
            return 'each model has a name of its own in lower-case letters, digits, - and _'
        names.add(name)
        licence = model.get('licence')
        if not isinstance(licence, dict) or set(licence) - {'name', 'restricted', 'url'} or not isinstance(licence.get('name'), str) \
                or not 0 < len(licence['name'].strip()) <= 80 or type(licence.get('restricted')) is not bool:
            return '%s: licence is {"name": "<the licence of these files>", "restricted": true when it forbids commercial use, else false}' % name
        if licence.get('url') is not None:
            try:
                check_url(licence['url'])
            except ValueError:
                return '%s: the licence\'s url must be an https address' % name
        if model.get('when') not in (None, 'asked'):
            return '%s: when is "asked" or left out' % name
        wanted = model.get('nodes')
        if wanted is not None and (not isinstance(wanted, list) or not wanted or not all(isinstance(node, str) for node in wanted)
                                   or (nodes is not None and set(wanted) - set(nodes))):
            return '%s: nodes names nodes of this plugin' % name
        files = model.get('files')
        if not isinstance(files, list) or not 0 < len(files) <= FILES:
            return '%s: files is a list of 1 to %d files' % (name, FILES)
        seen = []
        for row in files:
            wrong = _file_problem(row)
            if wrong:
                return '%s: %s' % (name, wrong)
            at = row['file'].lower()
            if any(at == other or at.startswith(other + '/') or other.startswith(at + '/') for other in seen):
                return '%s: %s is there twice' % (name, row['file'])
            seen.append(at)
            if sizes.setdefault(row['sha256'], row['bytes']) != row['bytes']:
                return '%s: one sha256 with two sizes' % name
    return 'the models are larger than %d GB together' % (BYTES // 2 ** 30) if sum(sizes.values()) >= BYTES else None


def address(value):
    """`value` when it is an https address of a site by its name; ValueError for a number, a name of the person's own network
    or a sign-in in it."""
    check_url(value)
    host = _host(value).rstrip('.')
    try:
        ipaddress.ip_address(host.strip('[]'))
    except ValueError:
        pass
    else:
        raise ValueError('an address by number')
    if '.' not in host or not host.rsplit('.', 1)[-1][:1].isalpha() or host.endswith(('.local', '.localhost', '.internal', '.lan', '.home', '.arpa')):
        raise ValueError('not a public site')
    return value


def content_problem(name, path):
    """None when the file at `path` holds what its name says, as far as its beginning tells; else why it is not used. A format
    that can run code is only itself under its own name: renamed to one that holds data, it would have passed for reviewed."""
    if name.lower().endswith(CODE):
        return None
    with open(path, 'rb') as handle:
        start = handle.read(8)
        if name.lower().endswith('.safetensors'):      # begins with the length of its header, which can look like any mark below
            length = int.from_bytes(start, 'little')
            try:
                header = json.loads(handle.read(length)) if len(start) == 8 and 2 <= length <= 100_000_000 else None
            except (ValueError, RecursionError):
                header = None
            return None if isinstance(header, dict) else 'it is not a safetensors file'
        if start[:2] == b'PK' or (start[:1] == b'\x80' and start[1:2] <= b'\x05'):
            return 'it is a file that can run code, under another name'
        if name.lower().endswith('.gguf') and start[:4] != b'GGUF':
            return 'it is not a GGUF file'
    return None


def _host(url):
    from urllib.parse import urlsplit
    return (urlsplit(url).hostname or '').lower()


def notes(value):
    """{review: [files whose format can run code], unreached: [files with no address reached from mainland China]} of a
    usable "models": the first keep a plugin out of the directory, unless its row there names those very files as reviewed."""
    files = [row for model in value or () for row in model['files']]
    return dict(review=[dict(file=row['file'], sha256=row['sha256']) for row in files if row['file'].lower().endswith(CODE)],
                unreached=[row['file'] for row in files if not row.get('mirror') and _host(row['url']) not in REACHED])


def unreviewed(value, row):
    """The files of a usable "models" that can run code and that the registry's row of this version does not name as
    reviewed (weights_reviewed: their SHA-256). Such a version is not published nor installed from the plugin list; the registry takes none and names none so far."""
    known = row.get('weights_reviewed') if isinstance(row.get('weights_reviewed'), list) else []
    return [found['file'] for found in notes(value)['review'] if found['sha256'] not in known]


def licence(value):
    """The registry's weights_licence of a usable "models": every licence named, restricted when one of them is."""
    if not value:
        return None
    names = list(dict.fromkeys(model['licence']['name'].strip() for model in value))
    return dict(name=', '.join(names)[:80], restricted=any(model['licence']['restricted'] for model in value))


def declared(manifest):
    """The models of a plugin.json as written; [] below interface 2, which had none. ValueError when they are unusable."""
    value = manifest.get('models')
    if value is None or type(manifest.get('api')) is not int or manifest['api'] < 2:
        return []
    wrong = problem(value)
    if wrong:
        raise ValueError(wrong)
    return value
