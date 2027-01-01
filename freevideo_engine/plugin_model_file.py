"""What plugin.json needs to know of a model file (plugin_models), from its address: size, SHA-256, licence, and an address
that stays the same file.

    find(url) -> {files: [{file, url, sha256, bytes}], licence: {name, restricted, url} or None, notes: [...]}
                 or {error, fix}

- Hugging Face: a file's address, or a repository's (its data files, one format of the weights): read from its listing.
  The address given back names the commit: at a branch's address the author's next upload is another file, and every new
  person's download would then fail its check.
- ModelScope (a file) and GitHub releases (a file with a digest): read from their listings.
- Anything else, and small files a listing has no SHA-256 for: read through once here, at most READ bytes.
Nothing is written to disk and no sign-in is used.
"""
import hashlib
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from . import plugin_models as models

READ = 4 * 2 ** 30
SECONDS = 240
HF = re.compile(r'https://(?:huggingface\.co|hf-mirror\.com)/([\w.-]+/[\w.-]+)(?:/(?:resolve|blob|tree)/([^/?#]+)(?:/([^?#]+))?)?/?(?:[?#].*)?')
SCOPE = re.compile(r'https://(?:www\.)?modelscope\.cn/models/([\w.-]+/[\w.-]+)/(?:resolve|file/view)/([^/?#]+)/([^?#]+)(?:[?#].*)?')
RELEASE = re.compile(r'https://github\.com/([\w.-]+/[\w.-]+)/releases/download/([^/?#]+)/([^/?#]+)(?:[?#].*)?')
SITES = ('https://huggingface.co', 'https://hf-mirror.com')


class Failed(Exception):
    def __init__(self, error, fix):
        super().__init__(error)
        self.answer = dict(error=error, fix=fix)


GONE = Failed('no public file at this address', 'open the model\'s page and take the address of its file; one that needs a sign-in cannot be used')
OFFLINE = Failed('the site did not answer', 'try once more later; no other address of the same file is known here')


def _json(url):
    from .plugin_publishing import Problem, http
    try:
        status, value = http('GET', url)
    except Problem:
        raise OFFLINE from None
    if status in (401, 403, 404):
        raise GONE
    if status != 200 or value is None:
        raise OFFLINE
    return value


class _Https(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        try:
            models.address(newurl)
        except ValueError as error:
            raise urllib.error.URLError(str(error)) from None
        return super().redirect_request(request, fp, code, msg, headers, newurl)


def _read(url):
    """(sha256, bytes) of the file at `url`, read through once."""
    try:
        models.address(url)
    except ValueError:
        raise Failed('not an https address', 'give the https address of the file itself') from None
    digest, size, began = hashlib.sha256(), 0, time.monotonic()
    try:
        with urllib.request.build_opener(_Https).open(urllib.request.Request(url, headers={'User-Agent': 'FreeVideo'}), timeout=60) as answer:
            if (answer.headers.get('Content-Type') or '').startswith('text/html'):
                raise Failed('a page, not a file', 'give the address the page\'s download key goes to')
            told = answer.headers.get('Content-Length') or ''
            if told.isdigit() and int(told) > READ:      # said before anything of it is read
                raise Failed('too large to read through here: %.1f GB' % (int(told) / 1e9), 'use a copy of the file on Hugging Face or ModelScope: their listings have its SHA-256')
            while block := answer.read(2 ** 20):
                digest.update(block)
                size += len(block)
                if size > READ or time.monotonic() - began > SECONDS:
                    raise Failed('too large to read through here', 'use a copy of the file on Hugging Face or ModelScope: their listings have its SHA-256')
    except urllib.error.HTTPError as error:
        raise (GONE if error.code in (401, 403, 404, 410) else OFFLINE) from None
    except (urllib.error.URLError, OSError):
        raise OFFLINE from None
    if not size:
        raise GONE
    return digest.hexdigest(), size


def _licence(name, url):
    """The licence as the site states it; None when it states none."""
    if not name:
        return None
    from .plugin_port import _restricted
    return dict(name=str(name)[:80], restricted=bool(_restricted(str(name))), url=url)


def _known(name):
    from . import plugin_licences
    return name.lower() in {known.lower() for known in plugin_licences.PERMISSIVE} | {'cc-by-4.0', 'cc-by-3.0', 'cc-by-sa-4.0', 'cdla-permissive-2.0'}


def _one_format(files):
    """A repository's data files without the same weights twice: its .safetensors when it has them, else its .onnx or .gguf.
    Of several files of one kind that are not parts of one model, the choice is the author's."""
    files = [row for row in files if row['path'].rpartition('/')[2].lower() not in ('requirements.txt', 'readme.txt', 'license.txt')]
    for ending in ('.safetensors', '.onnx', '.gguf'):
        if any(row['path'].endswith(ending) for row in files):
            return [row for row in files if row['path'].endswith((ending, *models.DATA[3:]))]
    return []


def _hugging_face(repo, ref, path):
    quoted = urllib.parse.quote(ref or 'main', safe='')
    for site in SITES:
        try:
            about = _json('%s/api/models/%s/revision/%s' % (site, repo, quoted))
            break
        except Failed as failed:
            if failed is not OFFLINE or site == SITES[-1]:
                raise
    if about.get('gated'):
        raise Failed('people must sign in and accept terms to download this model', 'use another copy the licence allows, or another model')
    commit, card = about['sha'], about.get('cardData') if isinstance(about.get('cardData'), dict) else {}
    path = urllib.parse.unquote(path) if path else None
    listing = _json('%s/api/models/%s/tree/%s%s?recursive=%s' % (site, repo, commit, '/' + urllib.parse.quote(path.rpartition('/')[0]) if path and '/' in path else '',
                                                                 'false' if path else 'true'))
    files = [row for row in listing if row.get('type') == 'file']
    chosen = [row for row in files if row['path'] == path] if path else _one_format(files)
    if not chosen:
        raise GONE if path else Failed('no .safetensors, .onnx or .gguf file in this repository', 'give the address of the file the plugin needs')
    if len(chosen) > models.FILES:
        raise Failed('%d files' % len(chosen), 'give the address of each file the plugin needs')
    rows = []
    for row in chosen:
        name = row['path'].rpartition('/')[2] if path else row['path']
        at = '%s/resolve/%s/%s' % (repo, commit, urllib.parse.quote(row['path']))
        lfs = row.get('lfs') or {}
        digest, size = (lfs['oid'], lfs['size']) if lfs.get('oid') else _read(site + '/' + at)
        rows.append(dict(file=name, url=SITES[0] + '/' + at, sha256=digest, bytes=size))
    name = card.get('license_name') if card.get('license') == 'other' else card.get('license')
    return rows, _licence(', '.join(map(str, name)) if isinstance(name, list) else name, '%s/%s' % (SITES[0], repo))


def _model_scope(repo, ref, path):
    path = urllib.parse.unquote(path)
    api = 'https://modelscope.cn/api/v1/models/' + repo
    data = _json('%s/repo/files?Revision=%s&Root=%s' % (api, urllib.parse.quote(ref, safe=''), urllib.parse.quote(path.rpartition('/')[0]))).get('Data') or {}
    row = next((row for row in data.get('Files') or [] if row.get('Path') == path and row.get('Sha256')), None)
    if row is None:
        raise GONE
    about = _json(api).get('Data') or {}
    url = 'https://modelscope.cn/models/%s/resolve/%s/%s' % (repo, urllib.parse.quote(row.get('Revision') or ref, safe=''), urllib.parse.quote(path))
    return [dict(file=path.rpartition('/')[2], url=url, sha256=row['Sha256'], bytes=row['Size'])], \
        _licence(about.get('LicenseName') or about.get('License'), 'https://modelscope.cn/models/' + repo)


def _release(url, repo, tag, name):
    row = next((row for row in _json('https://api.github.com/repos/%s/releases/tags/%s' % (repo, tag)).get('assets') or []
                if row.get('name') == urllib.parse.unquote(name)), None)
    if row is None:
        raise GONE
    digest = str(row.get('digest') or '')
    digest, size = (digest[7:], row['size']) if models.SHA256.fullmatch(digest[7:]) and digest.startswith('sha256:') else _read(url)
    return [dict(file=urllib.parse.unquote(name), url=url, sha256=digest, bytes=size)], None


def find(url):
    url = str(url or '').strip()
    try:
        if found := HF.fullmatch(url):
            rows, licence = _hugging_face(*found.groups())
        elif found := SCOPE.fullmatch(url):
            rows, licence = _model_scope(*found.groups())
        elif found := RELEASE.fullmatch(url):
            rows, licence = _release(url, *found.groups())
        else:
            digest, size = _read(url)
            name = urllib.parse.unquote(urllib.parse.urlsplit(url).path.rpartition('/')[2])
            rows, licence = [dict(file=name, url=url, sha256=digest, bytes=size)], None
    except Failed as failed:
        return dict(failed.answer)
    except (KeyError, TypeError, AttributeError, ValueError):
        return dict(OFFLINE.answer)
    notes = []
    if licence is None:
        notes.append('no licence of the weights is stated here: find it on the author\'s page and write it down as "licence"; the licence of the code is not that of the weights. Without one the plugin is not listed')
    elif licence['restricted']:
        notes.append('this licence forbids or limits commercial use: say so to the person before you use the model')
    elif not _known(licence['name']):
        notes.append('not a common open licence: read it on the model\'s page; when it forbids commercial use or is for some people only, "restricted" is true')
    said = models.notes([dict(files=rows)])
    if said['review']:
        notes.append('this format can run code when it is opened, so the plugin list does not take it: look for the .safetensors file of the same model')
    if said['unreached']:
        notes.append('mainland China does not reach this address well: look for the same file (the same sha256) on Hugging Face or ModelScope')
    wrong = next(filter(None, map(models._file_problem, rows)), None)
    if wrong:
        notes.append('plugin.json does not take it as it is: ' + wrong)
    return dict(files=rows, licence=licence, notes=notes)
