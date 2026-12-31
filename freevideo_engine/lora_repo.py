"""Adding a LoRA from a model repository (Hugging Face, its mirror, ModelScope).

Two steps. `look` reads the repository's file list and the first bytes of its .safetensors files, a few hundred KB in all,
and says what each one is, whether it can be used, how large it is and under which licence; nothing is downloaded. Adding
one of the files that were looked at puts it into the model queue (model_store) as a row of its own kind, so it waits,
pauses, resumes and survives a closed window like every other model download.

What is never done: no code of a repository is run or fetched, no file that can carry code (.bin, .pt, .ckpt, .pkl) is
taken, nobody is signed in and no terms are accepted for the user. The version is pinned to the full commit when the
repository is looked at; the file is compared with the SHA-256 of that listing before anything in it is read. Every
connection goes through lora_add's checks (https, public addresses only, again at each redirect), and the user's Hugging
Face token is sent to huggingface.co alone, and only when the site does not answer without it.
"""
import concurrent.futures
import hashlib
import http.client
import json
import math
import re
import struct
import threading
import time
import unicodedata
import uuid
from collections import Counter, OrderedDict
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

from . import canvas_origin, lora_add
from .lora_add import AddError, RESERVE, STAGING, SUFFIX, check_url, clean_name
from .long_paths import io_path
from .model_store import Cancelled, Provider

OFFICIAL, MIRROR, MODELSCOPE = 'https://huggingface.co', 'https://hf-mirror.com', 'https://www.modelscope.cn'
HOSTS = {'huggingface.co': 'huggingface', 'hf.co': 'huggingface', 'hf-mirror.com': 'huggingface', 'modelscope.cn': 'modelscope'}
REPO = re.compile(r'[A-Za-z0-9][\w.-]{0,95}/[A-Za-z0-9][\w.-]{0,95}', re.ASCII)
REVISION = re.compile(r'[\w][\w./-]{0,199}', re.ASCII)
COMMIT = re.compile(r'[0-9a-f]{40}')
SHA256 = re.compile(r'[0-9a-f]{64}')

FILES = 5000                    # entries of a listing
HEADS = 24                      # .safetensors files whose first bytes are read in one look
FIRST = 64 * 2**10              # most headers are smaller than this: one request
HEAD_BYTES = 16 * 2**20         # one header
LOOK_BYTES = 64 * 2**20         # everything one look reads
WHOLE = 33 * 10**9              # numbers in this model's own weights: 33.1 billion
LIST_BYTES = 16 * 2**20         # one page of a listing
PAGES = 10                      # pages of a listing: a site can go on sending empty ones for ever
WAIT = 30                       # seconds for one answer, from the connection to its last byte
LOOK_WAIT = 180                 # seconds for everything one look asks
OFFICIAL_FIRST, OFFICIAL_LAST = 3, 8     # when the mirror is asked too, and how long the official site may still answer
CARRY_CODE = ('.bin', '.pt', '.pth', '.ckpt', '.pkl', '.pickle')
GENERIC = ('adapter_model', 'pytorch_lora_weights', 'lora', 'model', 'diffusion_pytorch_model')
UNFINISHED = re.compile(r'experimental|(?:^|[-_./])(?:step|steps|ckpt|checkpoint|epoch|e)[-_]?\d+|[-_]\d{5,}(?=\.)', re.I)


# ─── the address ─────────────────────────────────────────────────────────────────────────────────────────────────

def address(text):
    """{host, repo, revision, file} for a repository or a file in one; None for a link to somewhere else."""
    if not isinstance(text, str):
        raise AddError('bad_url')
    text = text.strip()
    if REPO.fullmatch(text):
        return dict(host='huggingface', repo=text, revision=None, file=None)
    if '://' not in text:
        if text.lower().removeprefix('www.').split('/')[0] not in HOSTS:
            raise AddError('bad_url')
        text = 'https://' + text                       # copied from an address bar that leaves it out
    parts, _ = check_url(text)
    host = HOSTS.get(parts.hostname.lower().removeprefix('www.'))
    if host is None:
        return None
    names = [unquote(name) for name in parts.path.split('/') if name]
    if host == 'modelscope':
        if names[:1] != ['models']:
            raise AddError('not_repo')
        names = names[1:]
    repo, rest = '/'.join(names[:2]), names[2:]
    if not REPO.fullmatch(repo) or names[0] in ('datasets', 'spaces', 'docs', 'blog', 'collections', 'papers', 'api'):
        raise AddError('not_repo')
    revision = file = None
    if rest[:2] == ['file', 'view']:
        rest = rest[1:]
    if rest and rest[0] in ('tree', 'blob', 'resolve', 'raw', 'view') and len(rest) > 1:
        revision = rest[1]
        named = '/'.join(rest[2:]) or parse_qs(parts.query).get('fileName', [''])[0]
        file = named if named.lower().endswith(SUFFIX) else None
        if named and file is None and rest[0] != 'tree':
            raise AddError('carries_code' if named.lower().endswith(CARRY_CODE) else 'not_safetensors')
    if revision is not None and (not REVISION.fullmatch(revision) or '..' in revision):
        raise AddError('bad_url')
    return dict(host=host, repo=repo, revision=revision, file=file)


def plain(value, length=120):
    """Words somebody else wrote, as one line of ordinary text: no control characters, none that turn the writing round."""
    if not isinstance(value, str):
        return None
    return ''.join(c for c in value if unicodedata.category(c)[0] != 'C').strip()[:length] or None


# ─── reading a site ──────────────────────────────────────────────────────────────────────────────────────────────

class Site:
    """What one look reads, through lora_add's checked connections: a limit of bytes, a limit of time for each answer."""

    def __init__(self, *, opener=None, resolver=None, token=None):
        self.opener, self.resolver, self.token = opener, resolver, token
        self.lock, self.read, self.signed_in = threading.Lock(), 0, False
        self.ends = time.monotonic() + LOOK_WAIT

    def headers(self, signed, extra=()):
        def of(host):
            # Only the official site: a redirect to a storage host, and the mirror, never see the token.
            return dict(extra, **({'Authorization': 'Bearer ' + self.token} if signed and self.token and host == 'huggingface.co' else {}))
        return of

    def get(self, url, limit, *, span=None):
        """(bytes, the address that answered, its Link header). `span`: (first, last, whole size), which must be answered as asked."""
        try:
            return self._get(url, limit, span, self.signed_in)
        except AddError as error:
            if error.reason != 'sign_in' or self.signed_in or not self.token:
                raise
        answer = self._get(url, limit, span, True)
        self.signed_in = True
        return answer

    def _get(self, url, limit, span, signed):
        late, links = threading.Event(), []

        def end():
            late.set()
            for link in list(links):
                lora_add.abort(link)

        def check():
            if late.is_set():
                raise InterruptedError('late')
        extra = {'Range': 'bytes=%d-%d' % span[:2]} if span else {}
        left = min(WAIT, self.ends - time.monotonic())
        if left <= 0:
            raise AddError('connection')
        timer = threading.Timer(left, end)
        timer.daemon = True
        timer.start()
        try:
            response, link, final = lora_add._open(url, self.opener, self.resolver, check, links.append,
                                                   headers=self.headers(signed, extra), ok=(206,) if span else (200,))
            try:
                if span:
                    if (response.getheader('Content-Range') or '').strip() != 'bytes %d-%d/%d' % span:
                        raise AddError('server')
                    limit = span[1] - span[0] + 1
                data, following = response.read(limit + 1), response.getheader('Link')
            finally:
                response.close()
                link.close()
            check()
        except InterruptedError:
            raise AddError('connection') from None
        except (OSError, http.client.HTTPException):
            raise AddError('connection') from None
        finally:
            timer.cancel()
        if len(data) > limit or span and len(data) != limit:
            raise AddError('server')
        with self.lock:
            self.read += len(data)
            if self.read > LOOK_BYTES:
                raise AddError('too_much')
        return data, final, following

    def json(self, url):
        data, final, following = self.get(url, LIST_BYTES)
        try:
            return json.loads(data.decode('utf-8')), final, following
        except ValueError:
            raise AddError('server') from None


def _row(path, size, sha, date=None):
    """A listing's row, or None for one whose name or facts cannot be right."""
    if (not isinstance(path, str) or not path or len(path) > 1000 or path != (plain(path, 1000) or '') or '\\' in path
            or path.startswith('/') or any(part in ('', '.', '..') for part in path.split('/'))):
        return None
    if type(size) is not int or size < 0:
        return None
    return dict(file=path, bytes=size, sha256=sha if isinstance(sha, str) and SHA256.fullmatch(sha) else None, date=date)


def _all_from(host, *answered):
    """Whether every one of these addresses, the ones that answered in the end, is on `host`."""
    return all(urlsplit(address).hostname == host for address in answered)


def _commit(value):
    if not isinstance(value, str) or not COMMIT.fullmatch(value):
        raise AddError('server')
    return value


def _licence(name, link, page):
    link = link if isinstance(link, str) else None
    if link and not link.startswith('https://'):
        link = page if re.fullmatch(r'[\w.-]+', link) else None        # the name of a file in the repository
    return dict(name=plain(name), url=plain(link, 500))


def _huggingface(site, base, repo, revision):
    where = base + '/api/models/' + repo
    info, final, _ = site.json(where + ('/revision/' + quote(revision, safe='') if revision else ''))
    if not isinstance(info, dict):
        raise AddError('server')
    commit = _commit(info.get('sha'))
    rows, cursor, answered, more = [], None, [final], False
    for _ in range(PAGES):
        query = dict(recursive='true', limit='1000', **({'cursor': cursor} if cursor else {}))
        page, final, link = site.json(where + '/tree/' + commit + '?' + urlencode(query))
        answered.append(final)
        following = _cursor(link)
        if not isinstance(page, list):
            raise AddError('server')
        rows += [_row(item.get('path'), item.get('size'), (item.get('lfs') or {}).get('oid')) for item in page
                 if isinstance(item, dict) and item.get('type') == 'file']
        more = bool(following) and following != cursor
        if not more or len(rows) >= FILES:
            break
        cursor = following
    card = info.get('cardData') if isinstance(info.get('cardData'), dict) else {}
    bases = card.get('base_model')
    page = OFFICIAL + '/' + repo
    return dict(revision=commit, rows=rows[:FILES], cut=more or len(rows) > FILES,
                license=_card_licence(card, page),
                bases=[bases] if isinstance(bases, str) else [b for b in bases or () if isinstance(b, str)][:4] if isinstance(bases, list) else [],
                gated=bool(info.get('gated')), private=bool(info.get('private')), page=page,
                adult='not-for-all-audiences' in (info.get('tags') or ()),
                official=_all_from('huggingface.co', *answered))     # the checksums are the listing's


def _base_licence(site, bases):
    """The licence of the model the LoRA was made from, as its own page says it: it holds too, whatever the LoRA's page says."""
    if not bases or not REPO.fullmatch(bases[0]):
        return None
    try:
        info = site.json(OFFICIAL + '/api/models/' + bases[0])[0]
        return dict(repo=bases[0], **_card_licence(info['cardData'], OFFICIAL + '/' + bases[0]))
    except (AddError, KeyError, TypeError, AttributeError):
        return None


def _card_licence(card, page):
    named = card.get('license_name') if card.get('license') in (None, 'other') else card.get('license')
    return _licence(named or card.get('license'), card.get('license_link'), page)


def _dates(site, repo, revision):
    """When each file was last changed, for choosing between several; {} when the site does not say (a large repository
    gives them only in many small pages, and is not asked for the rest)."""
    try:
        page = site.json('%s/api/models/%s/tree/%s?recursive=true&expand=true' % (OFFICIAL, repo, revision))[0]
        return {row['path']: row['lastCommit']['date'][:10] for row in page if isinstance(row, dict) and row.get('type') == 'file'}
    except (AddError, KeyError, TypeError):
        return {}


def _cursor(link):
    """The next page's cursor from a listing's Link header. The site gives a whole address there; only the cursor in it is
    used, so a listing cannot send us elsewhere."""
    found = re.search(r'<([^>]+)>\s*;\s*rel="?next"?', link or '')
    return parse_qs(urlsplit(found[1]).query).get('cursor', [None])[0] if found else None


def _modelscope(site, repo, revision):
    where = MODELSCOPE + '/api/v1/models/' + repo
    info, *answered = site.json(where)[:2]
    info = info.get('Data') if isinstance(info, dict) else None
    if not isinstance(info, dict):
        raise AddError('server')
    wanted = revision or info.get('Revision') or 'master'
    if COMMIT.fullmatch(wanted):
        commit = wanted
    else:
        known, final, _ = site.json(where + '/revisions')
        answered.append(final)
        try:
            known = known['Data']['RevisionMap']
            commit = next(row['Sha'] for row in [*known.get('Branches', ()), *known.get('Tags', ())] if row['Revision'] == wanted)
        except StopIteration:
            raise AddError('not_found') from None
        except (KeyError, TypeError):
            raise AddError('server') from None
    listing, final, _ = site.json(where + '/repo/files?' + urlencode(dict(Revision=_commit(commit), Recursive='true')))
    try:
        files = [item for item in listing['Data']['Files'] if isinstance(item, dict) and item.get('Type') == 'blob']
    except (KeyError, TypeError):
        raise AddError('server') from None
    page = MODELSCOPE + '/models/' + repo
    bases = info.get('BaseModel')
    return dict(revision=commit, rows=[_row(item.get('Path'), item.get('Size'), item.get('Sha256')) for item in files[:FILES]],
                cut=len(files) > FILES, license=_licence(info.get('LicenseName') or info.get('License'), info.get('LicenseLink'), page),
                bases=[b for b in bases if isinstance(b, str)][:4] if isinstance(bases, list) else [],
                gated=False, private=False, page=page, adult=False, official=_all_from('www.modelscope.cn', final, *answered))


def listing(site, host, repo, revision, *, mirror=True):
    """The repository's facts and files, from the official site when it answers. The mirror is asked when it has not answered
    within a few seconds; what the official site says still wins if it comes in time."""
    if host == 'modelscope':
        return _modelscope(site, repo, revision)
    pool = concurrent.futures.ThreadPoolExecutor(2)
    started = time.monotonic()
    first = pool.submit(_huggingface, site, OFFICIAL, repo, revision)

    def official(seconds):
        try:
            return first.result(None if seconds is None else max(0, seconds)), None
        except concurrent.futures.TimeoutError:
            return None, AddError('connection')
        except AddError as error:
            if error.reason not in ('connection', 'unreachable', 'certificate', 'server'):
                raise                                  # it answered: no such repository, or not for this user
            return None, error
    try:
        found, error = official(OFFICIAL_FIRST if mirror else None)
        if found or not mirror:
            if found:
                return found
            raise error
        try:
            other = _huggingface(site, MIRROR, repo, revision)
        except AddError:
            other = None
        found, error = official(OFFICIAL_LAST - (time.monotonic() - started) if other else None)
        if found or other:
            return found or other
        raise error
    finally:
        pool.shutdown(wait=False)


def file_urls(source, *, mirror=True):
    """Where a pinned file is fetched from, in the order they are tried."""
    tail = '%s/resolve/%s/%s' % (source['repo'], source['revision'], quote(source['file'], safe='/'))
    if source['host'] == 'modelscope':
        return [MODELSCOPE + '/models/' + tail]
    return [OFFICIAL + '/' + tail] + ([MIRROR + '/' + tail] if mirror else [])


SITES = ('official', 'hf-mirror', 'modelscope')


def copy_of(source):
    """{repo, revision} of the same file on ModelScope, for one that is registered with it: found by its SHA-256, so a link that
    someone pasted has it as well."""
    from .schemes.read import load
    try:
        return next((row['source']['modelscope'] for row in load()['pieces'].values()
                     if (row.get('source') or {}).get('sha256') == source['sha256'] and 'modelscope' in row['source']), None)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def download_urls(source, sites):
    """Every address of a pinned file, in the order of `sites`. What came from one goes on from the next: the bytes are the same,
    and the whole is compared with its SHA-256."""
    if source['host'] == 'modelscope':
        return file_urls(source)
    urls = dict(zip(SITES, file_urls(source)))
    copy = copy_of(source) if 'modelscope' in sites else None
    if copy:
        urls.update(zip(('modelscope',), file_urls(dict(source, host='modelscope', **copy))))
    return [urls[site] for site in sites if site in urls]


# ─── what a file is ──────────────────────────────────────────────────────────────────────────────────────────────

def read_head(site, urls, size):
    """The header's bytes of a remote .safetensors file; ValueError when it is not one."""
    last = None
    for url in urls:
        try:
            data, _, _ = site.get(url, 0, span=(0, min(FIRST, size) - 1, size))
            if len(data) < 8:
                raise ValueError('Not a safetensors file')
            (length,) = struct.unpack('<Q', data[:8])
            if not 2 <= length <= HEAD_BYTES or 8 + length > size:
                raise ValueError('Not a safetensors file')
            if 8 + length > len(data):
                more, _, _ = site.get(url, 0, span=(len(data), 7 + length, size))
                data += more
            return data[8:8 + length]
        except AddError as error:
            last = error
            if error.reason in ('sign_in', 'too_much'):
                break
    raise last or AddError('connection')


def judge(text, size, targets=None, sha256=None):
    """What the file is, from its header: kind 'lora' (usable or not, and why), 'whole' (this model's weights as they are
    before any packing), 'packed' (the same model made smaller), 'other' (another model) or 'unknown'. `sha256`: of the file,
    where it is known; one that is offered ready to use (accel_known.listed) is usable whatever its header looks like."""
    from . import lora_check
    from .accel_known import listed, told
    shapes, metadata = lora_check.parse_header(text)
    header = json.loads(text)
    header.pop('__metadata__', None)
    try:
        end = max([int(row['data_offsets'][1]) for row in header.values()] or [0])
        types = Counter(str(row['dtype']) for row in header.values())
    except (KeyError, IndexError, OverflowError, TypeError, ValueError):       # 1e999 in a header is read as infinity
        raise ValueError('Not a safetensors file') from None
    if not shapes or 8 + len(text) + end != size:
        raise ValueError('Not a safetensors file')
    method = next((name for name, mark in (('lokr', '.lokr_w'), ('loha', '.hada_w')) if any(mark in key for key in shapes)), None)
    if method:
        return dict(kind='lora', usable=False, reason=method)
    skipped = []
    problem = lora_check.assess(shapes, int8_targets=targets, skipped=skipped, metadata=metadata)
    if problem is None or listed(sha256):
        said = told(metadata)
        return dict(kind='lora', usable=True, reason=None, partial=len(skipped), base=lora_check.summarize(shapes, metadata)['base'], **(dict(sampling=said) if said else {}))
    if problem['reason'] != 'format':
        return dict(kind='other' if problem['reason'] == 'other-model' and not _factors(shapes) else 'lora', usable=False, **problem)
    if _own_layers(shapes) >= 40:
        # Also smaller where nothing was packed: a build with its large projections cut down.
        packed = any(name not in ('BF16', 'F16', 'F32') for name in types) or sum(math.prod(shape) for shape in shapes.values()) < WHOLE
        return dict(kind='packed' if packed else 'whole', usable=False, reason='packed' if packed else 'whole')
    if _factors(shapes):
        return dict(kind='lora', usable=False, **problem)
    named = lora_check.family(shapes)
    return dict(kind='other' if named else 'unknown', usable=False, reason='other-model' if named else 'unknown', family=named)


def for_pictures(text):
    """A LoRA the video model cannot use, looked at as one for a picture model: what judge() says of a usable one, with that
    `model`, or None. The engine's own Python knows those models' layers; without it nothing is said."""
    from . import engine_helper, lora_check
    shapes = lora_check.parse_header(text)[0]
    if not any(mark in key for key in shapes for mark in ('.lora', 'lora_', '.lokr_w')):
        return None
    try:
        found = engine_helper.call('picture_lora_header', {name: list(shape) for name, shape in shapes.items()})
    except (engine_helper.EngineMissing, OSError, ValueError, RuntimeError):
        return None
    return dict(kind='lora', usable=True, reason=None, partial=0, target='image', model=found['model']) if found['ok'] else None


def _factors(shapes):
    return any('.lora_' in key or key.startswith('lora_') for key in shapes)


def _own_layers(shapes):
    """In how many of this model's blocks the file names an attention output or feed-forward weight that is not a LoRA's."""
    from . import lora_check
    from .lora_names import _targets
    found = set()
    for key in shapes:
        if key.endswith('.weight') and '.lora_' not in key:
            for target, split, _ in _targets(re.sub(r'^model\.', '', key.removesuffix('.weight'))):
                known = lora_check._find(target)
                if known and split is None and known.startswith('transformer_blocks.'):
                    found.add(known.split('.')[1])
    return len(found)


def target_of(bases, *names):
    """Whether a LoRA is for videos or for pictures: 'video', 'image', or None when nothing says so. The two models have the
    same layers at the same sizes, so the file cannot tell; its page and its names can."""
    said = ' '.join([*bases, *(name for name in names if name)]).lower()
    if re.search(r'h3[-_ ]?image', said):
        return 'image'
    return 'video' if any(re.search(r'minimax[-_ ]?h3|\bh3\b', base.lower()) for base in bases) else None


def choose(rows):
    """The file to tick first: usable, not a halfway state of the training, the newest name of the rest. None when none can."""
    usable = [row for row in rows if row.get('usable')]
    usable = [row for row in usable if row.get('target') != 'image'] or usable
    done = [row for row in usable if not UNFINISHED.search(row['file'])] or usable
    done = [row for row in done if 'pruned' not in row['file'].lower()] or done      # made for another build of the model
    if not done:
        return None
    number = lambda row: [(1, int(part), '') if part.isdigit() else (0, 0, part) for part in re.split(r'(\d+)', row['file'].lower())]
    latest = max((row['date'] or '' for row in done), default='')
    done = [row for row in done if (row['date'] or '') == latest] or done
    return max(done, key=number)['file']


def look(text, *, opener=None, resolver=None, token=None, mirror=True, targets=None, pictures=False):
    """What a repository holds, without downloading it. AddError when the address is not one or the site does not answer.
    `pictures`: a LoRA of a picture model is usable too."""
    where = address(text)
    if where is None:
        return dict(kind='link')
    site = Site(opener=opener, resolver=resolver, token=token)
    facts = listing(site, where['host'], where['repo'], where['revision'], mirror=mirror)
    if facts['gated'] and token and not site.signed_in and facts['official']:
        # Its list is open to all, but without the checksums; those come to a user who accepted its terms.
        site.signed_in = True
        try:
            facts = listing(site, where['host'], where['repo'], facts['revision'], mirror=False)
        except AddError:
            site.signed_in = False
    rows = [row for row in facts.pop('rows') if row]
    weights = [row for row in rows if row['file'].lower().endswith(SUFFIX)]
    if where['file']:
        weights = [row for row in weights if row['file'] == where['file']]
        if not weights:
            raise AddError('not_found')
    refused = sorted({Path(row['file']).suffix.lower() for row in rows if row['file'].lower().endswith(CARRY_CODE)})
    if not weights:
        raise AddError('carries_code' if refused else 'nothing')
    # Finished files first: a repository of a training can hold more than are read.
    weights.sort(key=lambda row: (bool(UNFINISHED.search(row['file'])), row['file'].count('/')))

    def one(row):
        source = dict(host=where['host'], repo=where['repo'], revision=facts['revision'], file=row['file'])
        if row['sha256'] is None:
            return dict(row, kind='unread', usable=False, reason='sign_in' if facts['gated'] else 'no_checksum')
        try:
            head = read_head(site, file_urls(source, mirror=mirror), row['bytes'])
            found = judge(head, row['bytes'], targets, row['sha256'])
            if pictures and not found['usable']:
                found = for_pictures(head) or found
        except AddError as error:
            return dict(row, kind='unread', usable=False, reason=error.reason)
        except (ValueError, RecursionError):
            return dict(row, kind='unknown', usable=False, reason='unreadable')
        if found['kind'] == 'lora' and not found.get('model'):
            found['target'] = target_of([*facts['bases'], *found.pop('base', {}).values()], where['repo'], row['file'])
        return dict(row, **found)
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        read = list(pool.map(one, weights[:HEADS]))
    read += [dict(row, kind='unread', usable=False, reason='many') for row in weights[HEADS:]]
    facts['license']['base'] = _base_licence(site, facts['bases']) if where['host'] == 'huggingface' else None
    if len([row for row in read if row['usable']]) > 1 and where['host'] == 'huggingface':
        dates = _dates(site, where['repo'], facts['revision'])
        read = [dict(row, date=dates.get(row['file'])) for row in read]
    return dict(kind='repo', **{key: where[key] for key in ('host', 'repo')}, **facts, public=not (site.signed_in or facts['gated'] or facts['private']),
                files=read, chosen=choose(read), refused=refused, read_bytes=site.read)


# ─── the files added ─────────────────────────────────────────────────────────────────────────────────────────────

def local_name(source):
    """The name the file gets here: its own last part, the repository's name where that says nothing, else one of ours."""
    try:
        name = clean_name(source['file'].rsplit('/', 1)[-1])
        if name[:-len(SUFFIX)].lower() in GENERIC:
            name = clean_name(source['repo'].split('/')[1] + SUFFIX)
        return name
    except AddError:
        return 'lora-' + source['sha256'][:12] + SUFFIX


class Added:
    """What was added from repositories: added-loras.json in the installation folder, written by the page service and by the
    downloader, each under the lock."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.path = self.folder / 'added-loras.json'

    def read(self, *, strict=False):
        """strict: for a caller that writes the file back; one that is there and cannot be read is raised, not taken for empty."""
        try:
            value = json.loads(io_path(self.path).read_text(encoding='utf-8'))
            rows = value['loras'] if value['version'] == 1 else {}
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            return {}
        except OSError:
            if strict:
                raise
            return {}
        return {key: row for key, row in rows.items() if self._valid(key, row)} if isinstance(rows, dict) else {}

    @staticmethod
    def _valid(key, row):
        try:
            source = row['source']
            return (key == 'lora-' + source['sha256'][:12] and bool(SHA256.fullmatch(source['sha256'])) and type(source['bytes']) is int
                    and source['bytes'] > 0 and source['host'] in ('huggingface', 'modelscope') and bool(REPO.fullmatch(source['repo']))
                    and bool(COMMIT.fullmatch(source['revision'])) and _row(source['file'], source['bytes'], None) is not None
                    and isinstance(row['folder'], str) and clean_name(row['name']) == row['name']
                    and (row.get('file') is None or clean_name(row['file']) == row['file']))
        except (KeyError, TypeError, AddError):
            return False

    def certain(self):
        """The rows, for a caller that acts on one being there or not: OSError when they cannot be read."""
        for wait in (.1, .2, .4, .8):                 # Windows refuses a file for the moment another program has it open
            try:
                return self.read(strict=True)
            except PermissionError:
                time.sleep(wait)
        return self.read(strict=True)

    def change(self, change):
        from .locking import runtime_lock
        from .monitoring import save
        with runtime_lock(self.folder / 'added-loras.lock', inherit=False, wait_seconds=10):
            rows = self.certain()
            answer = change(rows)
            save(self.path, dict(version=1, loras=rows))
            return answer

    def forget(self, row_id):
        return self.change(lambda rows: rows.pop(row_id, None))


def part_of(entry):
    """Where the download is kept until it is whole. Not a .partial name: those are swept after an hour, and a paused
    download may wait for days. One that is not in the queue (`queued` false) has nobody to go on with it later, and is."""
    name = entry['source']['sha256'][:32] + '.part' if entry.get('queued', True) else 'look-' + entry['source']['sha256'][:32] + '.partial'
    return io_path(Path(entry['folder']) / STAGING) / name


def fetch(entry, progress, check, *, opener=None, resolver=None, token=None, sites=SITES, track=None):
    """Bring the pinned file to its .part file, from where the last attempt stopped, and compare it with its SHA-256. A
    connection that is away is waited for, as with every large file (network.Reconnecting); not by one that is not in the
    queue: somebody looks at its progress, is told, and asks again. `track`: as lora_add._open."""
    from .network import Reconnecting
    source, part = entry['source'], part_of(entry)
    waits = Reconnecting(dict(resource_check=check), 'loras', part.name)
    try:
        part.parent.mkdir(parents=True, exist_ok=True)
        have = part.stat().st_size if part.is_file() else 0
    except OSError as error:
        raise lora_add._failure(error, 'not_writable') from None
    if not lora_add._free(part.parent, source['bytes'] - min(have, source['bytes']) + RESERVE):
        raise AddError('disk_space')
    urls, idle, last, wrong = download_urls(source, sites), 0, None, 0
    turn = taken = 0
    while True:
        check()
        if idle >= 2 * len(urls):
            last = last or AddError('incomplete')
            if not entry.get('queued', True):
                raise last
            last.connection = last.reason in ('connection', 'incomplete', 'unreachable') or getattr(last, 'busy', False)
            waits.wait(last, part.stat().st_size if part.is_file() else 0)
            idle = len(urls)        # each once more, then a longer wait
        before, whole = part.stat().st_size if part.is_file() else 0, False
        if before < source['bytes']:
            try:
                _transfer(urls[turn % len(urls)], part, source['bytes'], progress, check, opener, resolver, token, track)
                whole = True
            except AddError as error:
                if error.reason in ('disk_space', 'not_writable', 'taken'):
                    raise
                last = error
        try:
            size = part.stat().st_size if part.is_file() else 0
            right = size == source['bytes'] and _sha256(part, check) == source['sha256']
        except FileNotFoundError:                     # while it was read
            size, whole = 0, True
        except OSError as error:
            raise lora_add._failure(error, 'not_writable') from None
        if whole and not size:
            # Written to its last byte and gone: something on this computer takes it, and would take it again.
            taken += 1
            if taken >= 2:
                raise AddError('taken')
            continue
        if size == source['bytes']:
            if right:
                return part
            part.unlink()
            last, wrong = AddError('checksum'), wrong + 1
            if wrong >= 2:
                raise last
            turn += 1
            continue
        if size > source['bytes']:                    # never written by us: not a beginning of this file
            part.unlink()
        idle = 0 if size > before else idle + 1
        turn += 0 if size > before else 1


def _transfer(url, part, total, progress, check, opener, resolver, token, track=None):
    have = part.stat().st_size if part.is_file() else 0
    headers = lambda signed: Site(token=token).headers(signed, {'Range': 'bytes=%d-' % have} if have else {})

    def answer(signed):
        return lora_add._open(url, opener, resolver, check, track, headers=headers(signed), ok=(200, 206))
    try:
        response, link, _ = answer(False)
    except AddError as error:
        if error.reason != 'sign_in' or not token:
            raise
        response, link, _ = answer(True)
    try:
        if response.status == 206:
            if (response.getheader('Content-Range') or '').strip() != 'bytes %d-%d/%d' % (have, total - 1, total):
                raise AddError('server')
        else:
            have = 0                                  # the site sends the whole file again
            if (response.getheader('Content-Length') or str(total)).strip() != str(total):
                raise AddError('server')              # not the file that was looked at
        read, looked = getattr(response, 'read1', None) or response.read, 0.
        with lora_add._local(part, 'ab' if have else 'wb') as output:
            progress(have, total)
            while have < total:
                if time.monotonic() - looked > .3:    # check() reads the queue's file
                    looked = time.monotonic()
                    check()
                chunk = read(min(lora_add.CHUNK, total - have))
                if not chunk:
                    raise AddError('incomplete')
                output.write(chunk)
                have += len(chunk)
                progress(have, total)
    except InterruptedError:
        raise
    except (OSError, http.client.HTTPException) as error:
        raise lora_add._failure(error) from None
    finally:
        response.close()
        link.close()


def _sha256(path, check=lambda: None):
    digest = hashlib.sha256()
    with io_path(path).open('rb') as stream:
        while chunk := stream.read(8 * 2**20):
            check()
            digest.update(chunk)
    return digest.hexdigest()


def present(entry, check=lambda: None):
    """The name of a file in the LoRA folder that is this one already, or None."""
    try:
        for path in sorted(io_path(entry['folder']).glob('*' + SUFFIX)):
            if path.is_file() and path.stat().st_size == entry['source']['bytes'] and _sha256(path, check) == entry['source']['sha256']:
                return path.name
    except OSError:
        pass
    return None


def bring(entry, **options):
    """How lora_add.Adder gets a file that was seen in a look: the user's own copy when it is in the folder already."""
    def run(say, check, track):
        given = here(dict(entry['source'], usable=True), entry['folder'])
        if given is not None:
            return None, given
        say(name=entry['name'])
        try:
            return fetch(entry, lambda done, total: say(done=done, total=total), check, track=track, **options), entry['name']
        except InterruptedError:                      # stopped: nothing is left; one that broke off goes on from there
            lora_add._drop(part_of(entry))
            raise
    return run


_HASHES = {}


def here(row, folder):
    """The name of a usable file of a look that is in the LoRA folder already, or None. Each file is read once until it changes."""
    if not row.get('usable'):
        return None
    try:
        for path in sorted(io_path(folder).glob('*' + SUFFIX)):
            state = path.stat()
            if state.st_size != row['bytes']:
                continue
            now, kept = (state.st_size, state.st_mtime_ns), _HASHES.get(str(path))
            if kept is None or kept[0] != now:
                if len(_HASHES) >= 256:
                    _HASHES.clear()
                kept = _HASHES[str(path)] = (now, _sha256(path))
            if kept[1] == row['sha256']:
                return path.name
    except OSError:
        pass
    return None


class LoraProvider(Provider):
    """The model queue's rows for LoRAs added from repositories, one each."""
    kind = 'lora'

    def __init__(self, folder, *, opener=None, resolver=None, checker=None, token=None, sites=None):
        self.added, self.folder = Added(folder), folder
        self.opener, self.resolver, self.checker = opener, resolver, checker
        self.token, self.sites = token or saved_token, sites or (lambda: site_order(folder))
        self.known = {}

    def rows(self):
        try:
            self.known = self.added.certain()         # the downloader looks for its row here: refused is not gone
        except OSError:
            pass
        from . import method_tables
        out = []
        for row_id, entry in self.known.items():
            total, have, ready = entry['source']['bytes'], 0, False
            try:
                if entry.get('file'):
                    ready = io_path(Path(entry['folder']) / entry['file']).stat().st_size == total
                else:
                    have = min(total, part_of(entry).stat().st_size)
            except OSError:
                pass
            if not ready:                                 # what its first videos need comes with it
                total += method_tables.lacking(self.folder, method_tables.of_file(entry['source']['sha256']))
            out.append(dict(id=row_id, kind='lora', bytes=total, have_bytes=total if ready else have, needs=[], ready=ready,
                            unsupported=None, reused=bool(entry.get('reused'))))
        return out

    def ids_for(self, tier=None, options=None):
        return []                                     # no request needs a LoRA that the user did not choose

    def run(self, row_id, progress, check):
        from . import method_tables
        entry = self.added.certain()[row_id]
        size, tables = entry['source']['bytes'], method_tables.of_file(entry['source']['sha256'])
        after, whole = method_tables.lacking(self.folder, tables), progress
        progress = lambda done, total, *rest, **more: whole(done, total + after, *rest, **more)
        try:
            given = present(entry, check)
            reused = given is not None                # the user's own copy, wherever it came from: never deleted from here
            if not reused:
                part = fetch(entry, progress, check, opener=self.opener, resolver=self.resolver, token=self.token(), sites=self.sites())
                check()
                try:
                    given = lora_add.finish(part, entry['name'], entry['folder'], checker=self.checker or checker_for(entry['target'], entry['source']['sha256']))
                except AddError as error:
                    if not io_path(part).exists() and error.reason in ('unusable', 'incomplete'):
                        raise AddError('taken') from None        # between its last byte and the look at it
                    if error.reason in ('unusable', 'incomplete'):       # the same bytes would come again
                        _discard(entry)
                    raise
        except Cancelled:
            _discard(entry)
            self.added.forget(row_id)
            raise
        _discard(entry)                                # the staging folder; a part left of a file that turned out to be here
        self.added.change(lambda rows: rows[row_id].update(file=given, reused=reused) if row_id in rows else None)
        progress(size, size)
        method_tables.fetch(self.folder, tables, lambda done: progress(size + done, size), check)

    def cancelled(self, row_id):
        """As run() does when it is cancelled: the row leaves the list, so nobody could go on from the part or remove it."""
        try:
            entry = self.added.certain().get(row_id)
            if entry and not entry.get('file') and Path(entry['folder']).is_dir():
                _discard(entry)
                if not part_of(entry).exists():       # held by another program: its record stays, and the next add clears both
                    self.added.forget(row_id)
        except OSError:
            pass                                      # it is cancelled all the same; the next add clears it

    def left(self, row_id):
        entry = self.added.certain().get(row_id)
        if not entry or entry.get('file'):
            return None
        try:
            return part_of(entry).stat().st_mtime
        except FileNotFoundError:
            return None

    def remove(self, row_id):
        """Deletes the file only while it is still the one that was added, and only when it was fetched here. The record
        goes last: when the file or the record cannot be read now, both stay."""
        entry = self.added.certain().get(row_id)
        if entry and entry.get('file') and not entry.get('reused'):
            path = io_path(Path(entry['folder']) / entry['file'])
            if path.is_file() and path.stat().st_size == entry['source']['bytes'] and _sha256(path) == entry['source']['sha256']:
                path.unlink()
        self.added.forget(row_id)


def checker_for(target, sha256=None):
    """The installed model's own check of the whole file: the picture model's for its LoRAs, else lora_add's usual one. A file
    that is offered ready to use needs none beside its hash, which whoever fetched or copied it has compared: that check knows
    the LoRAs of people, and what it refuses is deleted and would be fetched again at every press."""
    from .accel_known import listed
    if listed(sha256):
        return lambda path: dict(usable=True, reason=None)
    if target == 'image':
        from .image_gen.loras import check_file
        return check_file
    return None


def _discard(entry):
    try:
        part_of(entry).unlink(missing_ok=True)
        part_of(entry).parent.rmdir()                 # only when it is empty
    except OSError:
        pass


def saved_token():
    """The token of this computer's own Hugging Face sign-in, if it is one."""
    from .hf_auth import validate
    from .prepared_model import token
    try:
        return validate(token() or '') or None
    except ValueError:
        return None


def uses_mirror(folder):
    """The mirror is left out when the user chose Hugging Face itself as the download source."""
    from .download_settings import read
    try:
        return read(Path(folder) / 'download-settings.json').get('source') != 'official'
    except (OSError, ValueError, AttributeError):
        return True


def site_order(folder):
    """The sites a file is asked of: the one that was chosen first, then those the speed test found faster. Only the official one
    when that was chosen, as for a look."""
    from .download_settings import read
    try:
        said = read(Path(folder) / 'download-settings.json')
        if said['source'] == 'official':
            return SITES[:1]
        rows = said.get('probe', {}).get('sources', {}).get('vdn-models', [])
        tested = [row['id'] for row in rows if row.get('ok') and row.get('id') in SITES]
        first = [said['source']] if said['source'] in SITES else []
        return tuple(dict.fromkeys([*first, *tested, *SITES]))
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        return SITES


def _wanted(found, file):
    """(the row of a file in a look, what is remembered as its source)."""
    row = next((row for row in found.get('files', ()) if row['file'] == file), None)
    if row is None or not row.get('usable'):
        raise AddError('unusable')
    source = {key: found[key] for key in ('host', 'repo', 'revision')}
    source.update({key: row[key] for key in ('file', 'bytes', 'sha256')}, license=found['license'])
    return row, source


def add(store, found, file, folder, target=None):
    """Put one file of a look into the queue. Returns its row id."""
    row, source = _wanted(found, file)
    target = row.get('target') or target
    if target not in ('video', 'image'):
        raise AddError('which_target')
    row_id, added = 'lora-' + row['sha256'][:12], store.providers['lora'].added
    states = {item['id']: item['state'] for item in store.table()['models'] if item['kind'] == 'lora'}

    def change(rows):
        # Cancelled while it waited. One that was fetched keeps its record: its file may be on a disk that is not connected.
        for old in [key for key, entry in rows.items() if states.get(key) == 'absent' and not entry.get('file')
                    and key != row_id and Path(entry['folder']).is_dir()]:
            _discard(rows.pop(old))
        if row_id in rows and states.get(row_id) not in ('absent', 'failed'):
            return
        rows[row_id] = dict(id='user/' + row['sha256'][:12], source=source, public=found['public'], official=found['official'],
                            target=target, folder=str(folder), name=local_name(source),
                            file=None, reused=False, checked=None, added=time.time())
    added.change(change)
    return row_id


# ─── the page's requests ─────────────────────────────────────────────────────────────────────────────────────────

class Looks:
    """The last few looks. Adding names one of them and a file in it, so what is downloaded is what the site's own listing
    said, not what a page sends."""

    def __init__(self, keep=8):
        self.lock, self.keep, self.found, self.running = threading.Lock(), keep, OrderedDict(), 0

    def run(self, text, **options):
        with self.lock:
            if self.running >= 2:
                raise AddError('busy')
            self.running += 1
        try:
            found = look(text, **options)
        finally:
            with self.lock:
                self.running -= 1
        if found['kind'] != 'repo':
            return found
        key = uuid.uuid4().hex
        with self.lock:
            self.found[key] = found
            while len(self.found) > self.keep:
                self.found.popitem(last=False)
        return dict(found, look=key)

    def get(self, key):
        with self.lock:
            found = self.found.get(key) if isinstance(key, str) else None
        if found is None:
            raise AddError('look_again')
        return found


def add_routes(routes, looks, folder, queue, *, options=lambda: {}, adder=lambda: None, sites=lambda: SITES):
    """`folder()`: the LoRA folder; `queue()`: (store, base) of the model table; `options()`: what a look is given;
    `adder()`: the one that adds a file behind a link (lora_add.Adder); `sites()`: whom a file is asked of, as fetch."""
    import asyncio
    from aiohttp import web
    from . import model_routes
    from .comfy_monitor import from_this_machine

    def reply(value, status=200):
        return web.json_response(value, status=status, headers={'Cache-Control': 'no-store'})

    async def body_of(request):
        if request.headers.get('X-FreeVideo-Library') != '1':
            raise web.HTTPForbidden(text='Add LoRA files from the FreeVideo page')
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise AddError('failed')
        return body

    async def answer(work):
        try:
            return reply(await work)
        except AddError as error:
            return reply({'reason': error.reason}, 400)
        except (OSError, ValueError, KeyError):
            return reply({'reason': 'failed'}, 400)

    @routes.post('/freevideo/lora/look')
    async def lora_look(request):
        async def work():
            body = await body_of(request)

            def run():
                found = looks.run(body.get('address'), pictures=body.get('pictures') is True, **options())
                return dict(found, files=[dict(row, here=here(row, folder())) for row in found['files']]) if found['kind'] == 'repo' else found
            return await asyncio.to_thread(run)
        return await answer(work())

    @routes.post('/freevideo/lora/look/add')
    async def lora_look_add(request):
        def start(body, own):
            row, source = _wanted(looks.get(body.get('look')), body.get('file'))
            given = {key: value for key, value in options().items() if key in ('opener', 'resolver')}
            entry = dict(source=source, folder=str(folder()), name=local_name(source), queued=False)
            # The sign-in is this computer's; a file that needs it is not fetched for another device.
            return adder().begin((source['sha256'], source['file']), bring(entry, token=options().get('token') if own else None, sites=sites(), **given),
                                 lora_add.for_pictures_too if row.get('target') == 'image' else None)

        async def work():
            body = await body_of(request)
            with canvas_origin.asked_by(request):
                return await asyncio.to_thread(start, body, from_this_machine(request))
        return await answer(work())

    @routes.post('/freevideo/lora/repo')
    async def lora_repo_add(request):
        if not from_this_machine(request):
            raise web.HTTPForbidden(text='LoRA files are added on the computer that runs FreeVideo')

        def start(body):
            found = looks.get(body.get('look'))
            store, base = queue()
            row_id = add(store, found, body.get('file'), folder(), body.get('target'))
            row = next((row for row in store.table()['models'] if row['id'] == row_id), None)
            if row is None:
                raise AddError('failed')
            state = model_routes.act(store, base, row_id, 'install') if 'install' in row['can'] else row['state']
            return dict(id=row_id, state=state)

        async def work():
            return await asyncio.to_thread(start, await body_of(request))
        return await answer(work())

    @routes.post('/freevideo/lora/repo/forget')
    async def lora_repo_forget(request):
        if not from_this_machine(request):
            raise web.HTTPForbidden(text='LoRA files are managed on the computer that runs FreeVideo')

        def forget(body):
            store, _ = queue()
            row = next((row for row in store.table()['models'] if row['id'] == body.get('id') and row['kind'] == 'lora'), None)
            if row is None or not row['reused']:
                raise AddError('failed')              # one that was fetched here is deleted, or cancelled, by the model queue
            store.providers['lora'].added.forget(row['id'])
            return dict(id=row['id'])

        async def work():
            return await asyncio.to_thread(forget, await body_of(request))
        return await answer(work())

    @routes.get('/freevideo/lora/repo')
    async def lora_repo_list(request):
        def read():
            store, _ = queue()
            entries = store.providers['lora'].added.read()
            rows = [row for row in store.table()['models'] if row['kind'] == 'lora' and row['state'] != 'absent']
            shown = ('id', 'source', 'public', 'official', 'target', 'name', 'file', 'checked')
            return dict(loras=[dict({key: entries[row['id']].get(key) for key in shown}, row=row['id'],
                                    **{key: row[key] for key in ('state', 'done', 'total', 'speed', 'reason', 'can', 'reused')}) for row in rows if row['id'] in entries])
        return await answer(asyncio.to_thread(read))


def register():
    """POST /freevideo/lora/look {address, pictures}: what a repository holds; .../add {look, file}: add one of its files, its
    progress and its stop those of /freevideo/lora/add. POST /freevideo/lora/repo {look, file, target}: add one
    of its files (this computer only). GET /freevideo/lora/repo: what was added and how far it is. POST
    /freevideo/lora/repo/forget {id}: take one off the list whose file the user already had; the file stays."""
    from . import host, lora_check, model_routes
    from .comfy_bridge import installation_root
    from .comfy_library import lora_folder
    server = host.server()
    if server is None or getattr(server, '_freevideo_lora_repo', None) is not None:
        return
    folders = host.folders()
    looks = server._freevideo_lora_repo = Looks()
    kept = []

    def queue():
        if not kept:
            kept.append(model_routes.build())
        return kept[0]
    add_routes(server.routes, looks, lambda: lora_folder(folders), queue,
               adder=lambda: server._freevideo_lora_add, sites=lambda: site_order(installation_root()), options=lambda: dict(token=saved_token(), mirror=uses_mirror(installation_root()), targets=lora_check.installed_targets()[1]))
