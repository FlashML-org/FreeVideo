"""A read-only look at a GitHub project before it is made into a plugin (internal).
freevideo_plugin_port_check(url) runs check(url): the AI calls it first and follows licence.answer.

Flow:
    1. parse(url): only https://github.com/<owner>/<repo> (optionally .git, a trailing slash or /tree/<ref>).
    2. GET api.github.com/repos/<owner>/<repo>: default branch, owner, description, stars, archived, licence.
    3. GET the commit of the ref (the default branch unless the address named one): everything after is that commit.
    4. Download codeload.github.com/<owner>/<repo>/tar.gz/<commit> with hard caps (200 MB compressed, 1 GB unpacked,
       50,000 members) and unpack it into <plugins root>/.porting/<owner>__<repo>-<commit[:12]>/. The dot folder is
       never read as a plugin (plugin_host.discover skips it). A second check of the same commit reuses the folder.
    5. Read the copy as data: licence files, SPDX-License-Identifier lines, the licence field of pyproject.toml,
       setup.cfg and package.json, third-party folders, copyright lines, what kind of project it is, its dependencies
       and the model weights it downloads (with their Hugging Face licence; None = nobody has said, so it has to be found
       out before publishing) and the "models" section of plugin.json for them (models, models_to_look_up), the projects it names as sources of its code (credits, with their licence on GitHub) and
       what each ComfyUI node takes and gives (plugin_port_read).
    6. licence.answer is plugin_licences.decide(every licence found, third-party folders included): port, same or
       author. Nothing else changes it; the AI explains it. For author, licence.why says which of three it is, so that
       nobody is told a project has no licence when it has one: none (no licence file and none stated anywhere read),
       unrecognised (there is one this module cannot name) or not_portable (named, and not one a port may carry, or
       several that do not go together); licence.look holds the addresses on GitHub of what could not be read.
    7. ported_from: what the port's registry entry carries (plugin_registry.port_problems):
       {repository, repository_id, owner_id, commit, licence, authors}. repository_id and owner_id are GitHub's numbers
       for the repository and its owner (names can be taken over, numbers are never reused). None when the answer is
       author (nobody but the author publishes it) or GitHub gave no numbers.

Safety (A5): nothing from the project is ever executed, imported or installed - no setup.py, no pip, no import, no
git. Unpacking takes only regular files and folders: links, devices, absolute names, '..' and names Windows cannot hold
are left out and listed in skipped, as are binary files over 5 MB. Files are written by this module with plain
permissions (never the archive's modes or owners) and every target is checked to stay inside the staging folder. Text is
read with errors='replace' and size caps. No sign-in is used: only public projects are read.
"""
from __future__ import annotations

import gzip
import importlib
import json
import os
import re
import secrets
import shutil
import tarfile
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path

from . import plugin_licences, plugin_port_read, plugin_rules
from .plugin_licences import ALIASES, _metadata_licence, fingerprint, spdx_expression

API = 'https://api.github.com'
CODELOAD = 'https://codeload.github.com'
HUGGING_FACE = 'https://huggingface.co'
STAGING = '.porting'
MAX_COMPRESSED = 200 * 1000 * 1000
MAX_UNPACKED = 1000 * 1000 * 1000
MAX_MEMBERS = 50_000
MAX_BINARY = 5 * 1000 * 1000
READ_CAP = 256 * 1024          # bytes read from one file for the scan
SCAN_FILES = 20_000            # files read for the scan (the count still covers all)
SPDX_LINES = 30
MAX_WEIGHTS, MAX_WEIGHT_LOOKUPS, MAX_DEPENDENCIES, MAX_COPYRIGHT, MAX_CREDIT_LOOKUPS = 50, 20, 200, 20, 20

OWNER = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}')
REPO = re.compile(r'(?!\.{1,2}$)(?!\.git$)[A-Za-z0-9._-]{1,100}')  # never '.', '..' or '.git'
REF = re.compile(r'(?!.*\.\.)(?!/)(?!.*//)[A-Za-z0-9._/-]{1,200}(?<!/)')
SHA = re.compile(r'[0-9a-f]{40}')
URL = re.compile(r'https://(?:www\.)?github\.com/([^/?#]+)/([^/?#]+?)(?:\.git)?(?:/tree/([^?#]+?))?/?')
THIRD_PARTY = {'third_party', 'third-party', 'thirdparty', '3rdparty', 'vendor', 'vendored', 'extern', 'external',
               'deps', 'node_modules'}
LICENCE_NAMES = ('LICENSE', 'LICENCE', 'COPYING', 'NOTICE')
TEXT_SUFFIXES = {'.py', '.pyi', '.ipynb', '.js', '.mjs', '.cjs', '.ts', '.tsx', '.jsx', '.c', '.cc', '.cpp', '.cxx',
                 '.h', '.hpp', '.cu', '.cuh', '.rs', '.go', '.java', '.kt', '.swift', '.m', '.mm', '.sh', '.ps1',
                 '.bat', '.lua', '.rb', '.php', '.cs', '.scala', '.r', '.jl', '.toml', '.cfg', '.ini', '.yaml', '.yml',
                 '.json', '.md', '.rst', '.txt', '.html', '.css', '.glsl', '.hlsl', '.metal', '.wgsl'}
WINDOWS_RESERVED = {'con', 'prn', 'aux', 'nul', *('com%d' % i for i in range(1, 10)), *('lpt%d' % i for i in range(1, 10))}
BAD_NAME = re.compile(r'[\x00-\x1f<>:"|?*\\]')


class Failed(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


# ------------------------------------------------------------------ the address

def guide(name):
    """Where one of the assistant's guides is on this computer: an assistant connected with the pasted text has no skill
    installed, and only what it calls can tell it the rules."""
    return str(Path(__file__).resolve().parent / 'agent/skill/freevideo/references' / (name + '.txt'))


def parse(url):
    """(owner, repo, ref or None) for https://github.com/<owner>/<repo>[.git][/][/tree/<ref>] (a query or #part is
    dropped); None otherwise."""
    if not isinstance(url, str) or len(url) > 400:
        return None
    found = URL.fullmatch(re.sub(r'[?#].*$', '', url.strip()))   # a pasted link often ends in #readme or ?tab=…
    if not found:
        return None
    owner, repo, ref = found.groups()
    if not OWNER.fullmatch(owner) or not REPO.fullmatch(repo):
        return None
    if ref is not None and not REF.fullmatch(ref):
        return None
    return owner, repo, ref


# ------------------------------------------------------------------ fetching

def _request():
    from .plugin_publishing import http
    return http


def open_url(url):
    """(status, readable response or None) for a download, without a token. Network failures raise OSError."""
    request = urllib.request.Request(url, headers={'User-Agent': 'FreeVideo'})
    try:
        return 200, urllib.request.urlopen(request, timeout=60)
    except urllib.error.HTTPError as error:
        error.close()
        return error.code, None
    except (urllib.error.URLError, TimeoutError) as error:
        raise OSError(str(error)) from None


def _github(request, path):
    """The JSON of a GitHub API GET, or Failed with the code the AI acts on."""
    try:
        status, value = request('GET', API + path, token=None)
    except Exception:  # plugin_publishing.Problem('offline') or a network error
        raise Failed('fetch_failed', 'GitHub is not reachable at the moment.') from None
    message = str((value or {}).get('message', '')).lower() if isinstance(value, dict) else ''
    if status in (403, 429) and ('rate limit' in message or status == 429):
        raise Failed('rate_limited', 'GitHub is limiting requests for a while; try again later.')
    if status in (404, 422, 451) or status == 401:
        raise Failed('not_found', 'There is no public GitHub project or branch at this address.')
    if status != 200 or not isinstance(value, dict):
        raise Failed('fetch_failed', 'GitHub did not answer the request.')
    return value


def _download(opener, url, target):
    """Stream url into target, at most MAX_COMPRESSED bytes."""
    try:
        status, response = opener(url)
    except OSError:
        raise Failed('fetch_failed', 'The project\'s files could not be downloaded.') from None
    if status == 404:
        raise Failed('not_found', 'GitHub has no files for this commit.')
    if status != 200 or response is None:
        raise Failed('fetch_failed', 'The project\'s files could not be downloaded.')
    total = 0
    try:
        with response, open(target, 'wb') as out:
            while True:
                chunk = response.read(1 << 20)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_COMPRESSED:
                    raise Failed('too_big', 'The project is larger than 200 MB compressed.')
                out.write(chunk)
    except OSError:
        raise Failed('fetch_failed', 'The project\'s files could not be downloaded.') from None


# ------------------------------------------------------------------ unpacking (as data)

def _member_path(name):
    """The member's path inside the project (the tarball's top folder taken off), or None when it is not safe."""
    name = name.replace('\\', '/')
    if name.startswith('/') or re.match(r'[A-Za-z]:', name):
        return None
    parts = [p for p in name.split('/') if p not in ('', '.')]
    if '..' in parts:
        return None
    parts = parts[1:]  # <repo>-<sha>/
    if not parts:
        return ''
    for part in parts:
        if BAD_NAME.search(part) or part.endswith(('.', ' ')) or part.split('.')[0].lower() in WINDOWS_RESERVED \
                or len(part) > 255:
            return None
    return '/'.join(parts)


def _is_binary(head):
    return b'\0' in head[:8192]


def _unpack(archive, folder):
    """Unpack only regular files and folders into folder; returns (skipped paths, file count)."""
    skipped, files, total, members = [], 0, 0, 0
    folder.mkdir(parents=True)
    base = os.path.realpath(folder)
    try:
        with tarfile.open(archive, 'r:gz') as tar:
            for member in tar:
                members += 1
                if members > MAX_MEMBERS:
                    raise Failed('too_big', 'The project has more than 50,000 files.')
                total += max(member.size, 0)
                if total > MAX_UNPACKED:
                    raise Failed('too_big', 'The project is larger than 1 GB unpacked.')
                path = _member_path(member.name)
                shown = path if path else member.name[:300]
                if path == '':
                    continue
                if path is None or not (member.isreg() or member.isdir()):
                    skipped.append(shown)
                    continue
                target = os.path.join(folder, *path.split('/'))
                if os.path.commonpath([base, os.path.realpath(target)]) != base:
                    skipped.append(shown)
                    continue
                if member.isdir():
                    if os.path.lexists(target) and not os.path.isdir(target):
                        skipped.append(shown)
                    else:
                        os.makedirs(target, exist_ok=True)
                    continue
                parent = os.path.dirname(target)
                if (os.path.lexists(parent) and not os.path.isdir(parent)) or os.path.isdir(target) \
                        or os.path.islink(target):
                    skipped.append(shown)
                    continue
                source = tar.extractfile(member)
                head = source.read(8192) if source else b''
                if member.size > MAX_BINARY and _is_binary(head):
                    skipped.append(shown)
                    continue
                os.makedirs(parent, exist_ok=True)
                with open(target, 'wb') as out:
                    out.write(head)
                    shutil.copyfileobj(source, out, 1 << 20)
                files += 1
    except (tarfile.TarError, EOFError, zlib.error, gzip.BadGzipFile):
        raise Failed('fetch_failed', 'The project\'s files could not be read.') from None
    return skipped, files


def _stage(root, owner, repo, sha, opener):
    """The staging folder of this commit (unpacked now or reused) and its record."""
    porting = Path(root) / STAGING
    name = '%s__%s-%s' % (owner.lower(), repo.lower(), sha[:12])
    folder, record = porting / name, porting / (name + '.json')
    try:
        kept = json.loads(record.read_text('utf-8'))
        if kept.get('commit') == sha and folder.is_dir() and not folder.is_symlink():
            return folder, kept
    except (OSError, ValueError, AttributeError):
        pass
    porting.mkdir(parents=True, exist_ok=True)
    part = porting / ('%s.part-%s' % (name, secrets.token_hex(4)))
    archive = porting / ('%s.part-%s.tar.gz' % (name, secrets.token_hex(4)))
    try:
        _download(opener, '%s/%s/%s/tar.gz/%s' % (CODELOAD, owner, repo, sha), archive)
        skipped, files = _unpack(archive, part)
        if folder.exists() or folder.is_symlink():
            if folder.is_symlink() or not folder.is_dir():
                folder.unlink()
            else:
                shutil.rmtree(folder)
        os.replace(part, folder)
        kept = dict(commit=sha, skipped=skipped, files=files)
        temporary = porting / (name + '.json.part')
        temporary.write_text(json.dumps(kept), 'utf-8')
        os.replace(temporary, record)
        return folder, kept
    finally:
        archive.unlink(missing_ok=True)
        if part.exists():
            shutil.rmtree(part, ignore_errors=True)


# ------------------------------------------------------------------ licences

def _decide_key(spdx):
    """What decide() sees: -only/-or-later/+ of one GNU licence are the same licence for the answer."""
    return re.sub(r'(-only|-or-later|\+)$', '', spdx or '')


COPYRIGHT = re.compile(r'^\s*(copyright\b\s*(?:\(c\)|©)?|\(c\)|©)\s*(.*)$', re.I)
YEAR = re.compile(r'\d{4}\b')


def _copyright_names(text):
    names = []
    for line in text.splitlines()[:400]:
        found = COPYRIGHT.match(line)
        if not found:
            continue
        lead, rest = found.group(1), found.group(2).strip()
        if not YEAR.match(rest) and not (lead.lower().startswith('copyright') and re.search(r'\(c\)|©', lead, re.I)):
            continue  # '(c) You must retain ...' is a list item; 'Copyright' alone is a word in the text
        if re.search(r'[<\[{]', rest) or 'free software foundation' in rest.lower():
            continue  # a template line or the licence's own copyright
        rest = re.sub(r'^(?:\(c\)|©)\s*', '', rest, flags=re.I)
        rest = re.sub(r'^\d{4}(?:\s*[-–,]\s*(?:\d{4}|present))*\s*,?\s*', '', rest, flags=re.I)
        rest = re.sub(r'\s*all rights reserved\.?\s*$', '', rest, flags=re.I).strip(' .,')
        if rest and len(rest) <= 200:
            names.append(rest)
    return names


# ------------------------------------------------------------------ reading the copy

def _read(path, cap=READ_CAP):
    try:
        with open(path, 'rb') as f:
            return f.read(cap).decode('utf-8', errors='replace')
    except OSError:
        return ''


HF_ID = r'[A-Za-z0-9][A-Za-z0-9_.-]{0,95}/[A-Za-z0-9][A-Za-z0-9_.-]{0,95}'
HF_CALL = re.compile(r'(?:from_pretrained|hf_hub_download|snapshot_download)\(\s*(?:repo_id\s*=\s*)?["\'](%s)["\']' % HF_ID)
HF_REPO_ID = re.compile(r'\brepo_id\s*=\s*["\'](%s)["\']' % HF_ID)
WEIGHT_URL = re.compile(r'https://[^\s"\'<>()\[\]`]+?\.(?:safetensors|ckpt|pth|bin|onnx)(?:\?[^\s"\'<>()\[\]`]*)?(?=[\s"\'<>()\[\]`]|$)')
HF_URL = re.compile(r'https://huggingface\.co/(%s)/(?:resolve|blob)/' % HF_ID)
SPDX_LINE = re.compile(r'SPDX-License-Identifier:\s*([A-Za-z0-9.+\-() ]+)')


def _restricted(licence):
    if not licence:
        return None
    low = licence.lower()
    return bool(re.search(r'(?:^|[^a-z])nc(?:[^a-z]|$)', low) or any(
        word in low for word in ('non-commercial', 'noncommercial', 'research', 'openrail')))


def _weights_licence(request, repo_id):
    try:
        status, value = request('GET', '%s/api/models/%s' % (HUGGING_FACE, repo_id))
    except Exception:
        return None
    if status != 200 or not isinstance(value, dict):
        return None
    card = value.get('cardData') if isinstance(value.get('cardData'), dict) else {}
    licence = card.get('license')
    if isinstance(licence, list):
        licence = ', '.join(str(x) for x in licence)
    if licence == 'other' and isinstance(card.get('license_name'), str):
        licence = card['license_name']
    return str(licence)[:100] if licence else None


MODEL_FILES, MODEL_SECONDS = 8, 25


def _models(weights, find):
    """(plugin.json's "models" for the weights whose site lists size and SHA-256, the sources that are still to be looked up
    with freevideo_plugin_model_file). Files of one repository are one model. A licence nobody stated is left out, so that
    it is found out and written down before the plugin passes the check. find(url): plugin_model_file.find."""
    from concurrent.futures import ThreadPoolExecutor, wait
    from . import plugin_models
    listed = {}
    for row in weights:
        source = row['source'] if row['source'].startswith('https://') else '%s/%s' % (HUGGING_FACE, row['source'])
        if re.match(r'https://(?:huggingface\.co|(?:www\.)?modelscope\.cn)/', source) and len(listed) < MAX_WEIGHT_LOOKUPS:
            listed[row['source']] = source
    pool = ThreadPoolExecutor(8)
    asked = {source: pool.submit(find, url) for source, url in listed.items()}
    wait(asked.values(), timeout=MODEL_SECONDS)
    pool.shutdown(wait=False, cancel_futures=True)
    models, left = {}, []
    for row in weights:
        future = asked.get(row['source'])
        found = future.result() if future and future.done() and not future.cancelled() and not future.exception() else {}
        files = found.get('files') or []
        if not 0 < len(files) <= MODEL_FILES:       # a repository of many files: which of them it needs is in the code
            left.append(row['source'])
            continue
        repo = re.sub(r'^https://[^/]+/(?:models/)?', '', listed[row['source']])
        repo = '/'.join(repo.split('/')[:2])
        model = models.setdefault(repo.lower(), dict(name=re.sub(r'[^a-z0-9_-]+', '-', repo.split('/')[1].lower()).strip('-_')[:64] or 'model',
                                                     licence=found.get('licence'), files=[]))
        have = {kept['file'].lower() for kept in model['files']}
        model['files'] += [kept for kept in files if kept['file'].lower() not in have]
    rows, names = [], set()
    for model in models.values():
        whole, count = model['name'], 1
        while model['name'] in names or plugin_models.RESERVED.fullmatch(model['name']):
            count += 1
            tail = '-%d' % count
            model['name'] = whole[:64 - len(tail)].rstrip('-_') + tail
        names.add(model['name'])
        if model['licence'] is None:
            del model['licence']
        rows.append(model)
    return rows, left


def _credit_licences(request, rows):
    """Each named project gets `licence`: GitHub's name for it, or None (none, not recognised, not read). A pack under one
    licence can hold a file taken from a project under another."""
    looked = 0
    for row in rows:
        row['licence'] = None
        if row['project'] is None or looked >= MAX_CREDIT_LOOKUPS:
            continue
        looked += 1
        try:
            value = _github(request, '/repos/' + row['project']).get('license')
        except Failed as failed:
            if failed.code != 'not_found':
                looked = MAX_CREDIT_LOOKUPS      # GitHub's limit is used up or it is out of reach: the rest stay unread
            continue
        spdx = value.get('spdx_id') if isinstance(value, dict) else None
        row['licence'] = spdx if spdx != 'NOASSERTION' else None
    return rows


def _kind(texts):
    joined = texts
    if any('NODE_CLASS_MAPPINGS' in t for t in joined):
        return 'comfyui_node'
    if any(re.search(r'\bmodules\.scripts\b|\bscripts\.Script\b', t) for t in joined):
        return 'a1111_extension'
    if any(re.search(r'^\s*(?:import gradio|from gradio\b)', t, re.M) for t in joined):
        return 'gradio_demo'
    if any(re.search(r'^\s*(?:import|from) diffusers\b', t, re.M) for t in joined) or any(
            re.search(r'^\s*(?:import|from) transformers\b', t, re.M) and 'from_pretrained' in t for t in joined):
        return 'diffusers_inference'
    return 'library_or_command_line'


def _licence_file(rel, upper, suffix):
    """LICENSE*, LICENCE*, COPYING*, NOTICE* and the files of a LICENSES/ folder - not code named license.py."""
    if suffix in TEXT_SUFFIXES - {'.txt', '.md', '.rst'}:
        return False
    parent = rel.split('/')[-2].upper() if '/' in rel else ''
    return upper.startswith(LICENCE_NAMES) or parent in ('LICENSES', 'LICENCES')


LICENCE_WORDS = re.compile(r'warrant|permission|permitted|copyright|rights|terms|conditions|redistribut', re.I)


def _licence_file_spdx(text, upper, suffix):
    """The licence of a licence-named file; None when it holds no licence: a NOTICE of attributions, or a short
    documentation page that only names or includes the licence (docs/license.rst: '.. literalinclude:: ../LICENSE')."""
    spdx = fingerprint(text)
    if spdx != 'unknown':
        return spdx
    if upper.startswith('NOTICE'):
        return None
    if suffix in ('.md', '.rst', '.txt') and len(text) < 2000:
        named = [s for s in spdx_expression(text.strip().splitlines()[0][:100] if text.strip() else '')
                 if s != 'unknown']
        title = re.sub(r'\s+licen[cs]e\s*$', '', (text.strip().splitlines() or [''])[0], flags=re.I).strip(' #=*')
        named = named or [s for s in spdx_expression(title) if s != 'unknown'] or ([ALIASES[title.lower()]]
                                                                                   if title.lower() in ALIASES else [])
        if named:
            return named[0]
        if not LICENCE_WORDS.search(text):
            return None
    return 'unknown'


def _third_party(rel):
    return any(part.lower() in THIRD_PARTY for part in rel.split('/')[:-1])


# A licence stated in a project file or a README, whether or not it could be read as one.
STATES_LICENCE = re.compile(r'licen[cs]e[\w-]{0,40}["\']?[ \t]*[=:][ \t]*(?!(?:""|\'\'|\[\]|None|null|false)[ \t,)}]*$)\S', re.I | re.M)
README_LICENCE = re.compile(r'\blicen[cs](?:e|ed|ing)\b|许可', re.I)
PROJECT_FILES = {'pyproject.toml', 'setup.cfg', 'setup.py', 'package.json'}


def _licence_files_read(directory):
    """The names (lower case) of the licence files in one folder that scan() gives a row of their own."""
    names = set()
    for name in os.listdir(directory):
        path, upper, suffix = os.path.join(directory, name), name.upper(), os.path.splitext(name)[1].lower()
        if (upper.startswith(LICENCE_NAMES) and not upper.startswith('NOTICE') and _licence_file(name, upper, suffix)
                and os.path.isfile(path) and not os.path.islink(path) and _licence_file_spdx(_read(path), upper, suffix)):
            names.add(name.lower())
    return names


def scan(folder, request=None, own=''):
    """Everything the check reports about a staged copy (read as data). stated: files that speak of a licence and gave no
    row in found. own: the project's own owner/name, not another source of its code."""
    found, third, names, dependencies, python, weights = [], [], [], [], [], {}
    stated, top = [], _licence_files_read(folder)
    spdx_seen, sources, library = {}, [], {}
    count = 0
    for directory, folders, files in os.walk(folder):
        folders[:] = sorted(f for f in folders if not os.path.islink(os.path.join(directory, f)))
        for name in sorted(files):
            path = os.path.join(directory, name)
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            count += 1
            if count > SCAN_FILES:
                continue
            rel = os.path.relpath(path, folder).replace(os.sep, '/')
            listing = third if _third_party(rel) else found
            upper, suffix = name.upper(), os.path.splitext(name)[1].lower()
            if _licence_file(rel, upper, suffix):
                text = _read(path)
                spdx = _licence_file_spdx(text, upper, suffix)
                if spdx:
                    listing.append(dict(path=rel, spdx=spdx))
                elif listing is found:
                    stated.append(rel)
                if listing is found:
                    names += [(rel.count('/'), n) for n in _copyright_names(text)]
                continue
            readme = '/' not in rel and upper.startswith('README')
            if suffix not in TEXT_SUFFIXES and not name.startswith('requirements') and not readme:
                continue
            text = _read(path)
            before = len(listing)
            for line in text.splitlines()[:SPDX_LINES]:
                hit = SPDX_LINE.search(line)
                if hit:
                    for spdx in spdx_expression(hit.group(1)):
                        key = (listing is third, spdx)
                        if key in spdx_seen:
                            spdx_seen[key]['files'] += 1
                        else:
                            spdx_seen[key] = dict(path=rel, spdx=spdx, files=1)
                            listing.append(spdx_seen[key])
                    break
            low = name.lower()
            # A copied library's field never points at the project's own licence, only at one beside it.
            read = (_licence_files_read(directory) if low in PROJECT_FILES else set()) | (top if listing is found else set())
            if low == 'pyproject.toml':
                listing.extend(dict(path=rel, spdx=s) for s in _pyproject(text, dependencies, read))
            elif low == 'setup.cfg':
                listing.extend(dict(path=rel, spdx=s) for s in _setup_cfg(text, read))
            elif low == 'package.json':
                try:
                    value = json.loads(text)
                    licence = value.get('license') if isinstance(value, dict) else None
                except ValueError:
                    licence = None
                if isinstance(licence, str):
                    listing.extend(dict(path=rel, spdx=s) for s in _metadata_licence(licence, read))
            elif low.startswith('requirements') and low.endswith('.txt') and listing is found:
                for line in text.splitlines():
                    line = line.strip()
                    if line and not line.startswith('#'):
                        dependencies.append(line[:200])
            if listing is found and len(listing) == before and (
                    README_LICENCE.search(text) if readme else low in PROJECT_FILES and STATES_LICENCE.search(text)):
                stated.append(rel)
            if suffix in ('.py', '.ipynb'):
                python.append(text)
                library.update(plugin_port_read.library_models(text))
            if readme or suffix in ('.py', '.js', '.ts', '.c', '.cc', '.cpp', '.cu', '.h', '.hpp'):
                sources += plugin_port_read.credits(rel, text, own, readme)
            if suffix in ('.py', '.ipynb', '.md', '.json', '.yaml', '.yml', '.txt', '.sh', '.cfg', '.toml'):
                for hit in (*HF_CALL.finditer(text), *HF_REPO_ID.finditer(text)):
                    weights.setdefault(hit.group(1), dict(source=hit.group(1), repo=hit.group(1)))
                for hit in WEIGHT_URL.finditer(text):
                    url = hit.group(0)
                    repo = HF_URL.match(url)
                    weights.setdefault(url, dict(source=url, repo=repo.group(1) if repo else None))
    rows = []
    looked = {}
    for row in list(weights.values())[:MAX_WEIGHTS]:
        repo = row['repo']
        licence = None
        if repo and request is not None:
            if repo not in looked and len(looked) < MAX_WEIGHT_LOOKUPS:
                looked[repo] = _weights_licence(request, repo)
            licence = looked.get(repo)
        rows.append(dict(source=row['source'], licence=licence, restricted=_restricted(licence)))
    rows += [dict(source=source, licence=licence, restricted=_restricted(licence)) for source, licence in list(library.items())[:MAX_WEIGHTS]]
    unique = list(dict.fromkeys(dependencies))[:MAX_DEPENDENCIES]
    names = [n for _, n in sorted(names, key=lambda row: row[0])]  # the project's own licence files first
    return dict(found=found, third_party=third, stated=stated, copyright=list(dict.fromkeys(names))[:MAX_COPYRIGHT],
                dependencies=unique, weights=rows, kind=_kind(python), files=count,
                credits=plugin_port_read.grouped(sources), nodes=plugin_port_read.nodes(python))


def _pyproject(text, dependencies, read=()):
    try:
        value = plugin_rules.toml(text)
    except Exception:
        return []
    project = value.get('project') if isinstance(value.get('project'), dict) else {}
    for line in project.get('dependencies') or ():
        if isinstance(line, str):
            dependencies.append(line[:200])
    poetry = ((value.get('tool') or {}).get('poetry') or {}) if isinstance(value.get('tool'), dict) else {}
    if isinstance(poetry, dict) and isinstance(poetry.get('dependencies'), dict):
        dependencies.extend('%s %s' % (k, v if isinstance(v, str) else '') for k, v in poetry['dependencies'].items()
                            if k != 'python')
    licence = project.get('license')
    if isinstance(licence, dict):
        licence = licence.get('text')  # {file = ...} points at a file the scan reads anyway
    if not isinstance(licence, str) and isinstance(poetry, dict):
        licence = poetry.get('license')
    return _metadata_licence(licence, read) if isinstance(licence, str) else []


def _setup_cfg(text, read=()):
    try:
        configparser = importlib.import_module('configparser')      # by its name, for the reason of plugin_rules.toml
    except ImportError:
        return []
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(text)
        licence = parser.get('metadata', 'license', fallback=None)
    except (configparser.Error, ValueError):
        return []
    return _metadata_licence(licence, read) if licence else []


# ------------------------------------------------------------------ the check

def _freevideo_plugin(folder):
    """The id in a FreeVideo plugin.json found in the project (at most four folders deep), or None. A plugin.json counts when
    it names an id like <owner>/<name> and the api number FreeVideo's own files carry."""
    base = Path(folder)
    seen = 0
    for path, names, files in os.walk(base):
        depth = len(Path(path).relative_to(base).parts)
        if depth >= 4:
            names[:] = []
        for name in files:
            if name.lower() not in ('plugin.json', 'pyproject.toml'):
                continue
            seen += 1
            if seen > 50:
                return None
            try:
                text = (Path(path) / name).read_text(encoding='utf-8')[:262144]
                if name.lower() == 'pyproject.toml':      # the engine reads [tool.freevideo] too, when there is no plugin.json
                    value = (plugin_rules.toml(text).get('tool') or {}).get('freevideo')
                else:
                    value = json.loads(text)
            except (OSError, ValueError, ImportError, AttributeError):      # AttributeError: `tool = "x"`, not a table
                continue
            plugin_id = value.get('id') if isinstance(value, dict) else None
            if isinstance(plugin_id, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}/[a-z0-9][a-z0-9-]{0,63}', plugin_id) and 'api' in value:
                return plugin_id
    return None


MOST_LOOK = 3


def _why_not(answer, rows, stated, repository, commit):
    """(why, look) of an author answer, see the module's 6.; (None, []) for the others. rows: every licence found."""
    if answer != plugin_licences.AUTHOR:
        return None, []
    named = [r for r in rows if r['spdx'] not in ('unknown', 'NOASSERTION')]
    unnamed = [r['path'] for r in rows if r not in named]
    if any(plugin_licences.kind(_decide_key(r['spdx'])) == plugin_licences.AUTHOR for r in named):
        return 'not_portable', []
    if unnamed or (stated and not rows):
        paths = [p for p in dict.fromkeys(unnamed + (stated if not rows else [])) if p]
        return 'unrecognised', ['%s/blob/%s/%s' % (repository, commit, urllib.parse.quote(p)) for p in paths[:MOST_LOOK]] or [repository]
    return ('not_portable' if rows else 'none'), []


def check(url, *, request=None, root=None, opener=None, find=None):
    """What the project at url is and what its licence allows a port to do; {error, message} when it cannot be read.
    request(method, url, **kw) -> (status, JSON) as plugin_publishing.http; opener(url) -> (status, response) for the
    tarball; root: the plugins root (plugin_host.root())."""
    parsed = parse(url)
    if parsed is None:
        return dict(error='not_github', message='Only addresses like https://github.com/<owner>/<project> can be made into a plugin.')
    owner, repo, ref = parsed
    request = request or _request()
    if find is None and request is _request():      # asked over the real network: the sites with the models are too
        from .plugin_model_file import find
    opener = opener or open_url
    if root is None:
        from . import plugin_host
        root = plugin_host.root()
    try:
        info = _github(request, '/repos/%s/%s' % (owner, repo))
        full = str(info.get('full_name') or '%s/%s' % (owner, repo))
        if '/' in full and OWNER.fullmatch(full.split('/')[0]) and REPO.fullmatch(full.split('/')[1]):
            owner, repo = full.split('/')
        ref = ref or info.get('default_branch')
        if not isinstance(ref, str) or not REF.fullmatch(ref):
            raise Failed('not_found', 'The project has no branch to read.')
        commit = _github(request, '/repos/%s/%s/commits/%s' % (owner, repo, urllib.parse.quote(ref, safe='/')))
        sha = str(commit.get('sha') or '')
        if not SHA.fullmatch(sha):
            raise Failed('fetch_failed', 'GitHub did not name the commit.')
        folder, kept = _stage(root, owner, repo, sha, opener)
    except Failed as failed:
        return dict(error=failed.code, message=failed.message)
    found_plugin = _freevideo_plugin(folder)
    if found_plugin:      # already a FreeVideo plugin (also a withdrawn or stopped one): not made again from its code
        shutil.rmtree(folder, ignore_errors=True)
        from . import plugin_stop
        closed = ('When it is not in the list and installing from GitHub is closed, tell the person: "This repository already is a FreeVideo plugin, '
                  'but it is not under “All plugins”, and only the plugins there can be installed for now." (zh: "这个仓库已经是 FreeVideo 插件，'
                  '但“全部插件”里没有它。目前只能安装“全部插件”里的插件。") and stop, and do not copy its code, for a changed version either.')
        opened = ('When it is not in the list, after asking once as references/plugin-make.md says, install it from its GitHub address as it is; do not port it and do not copy its code, '
                  'for a changed version either.')
        return dict(error='already_a_plugin', plugin=found_plugin,
                    message=('This project already is a FreeVideo plugin (%s). Do not port it. When it is in the plugin list, install it from there; '
                             'for a changed version, start from the installed one with based_on. ' % found_plugin) + (opened if plugin_stop.github_open() else closed))
    seen = scan(folder, request, '%s/%s' % (owner, repo))
    models, left = _models(seen['weights'], find) if find else ([], [row['source'] for row in seen['weights']])
    owner_info = info.get('owner') if isinstance(info.get('owner'), dict) else {}
    api_spdx = ((info.get('license') or {}).get('spdx_id') if isinstance(info.get('license'), dict) else None)
    found = list(seen['found'])
    if api_spdx and api_spdx != 'NOASSERTION':  # NOASSERTION: GitHub could not tell; the files speak for themselves
        found.insert(0, dict(path=None, spdx=api_spdx))
    repository = 'https://github.com/%s/%s' % (owner, repo)
    answer, licence = plugin_licences.decide([_decide_key(f['spdx']) for f in found + seen['third_party']])
    why, look = _why_not(answer, found + seen['third_party'], seen['stated'], repository, sha)
    if why == 'none' and api_spdx:                # GitHub saw a licence that the copy does not show
        why, look = 'unrecognised', [repository]
    login = str(owner_info.get('login') or owner)
    numbers = (info.get('id'), owner_info.get('id'))
    ported_from = dict(repository=repository, repository_id=numbers[0],
                       owner_id=numbers[1], commit=sha, licence=licence, authors=[login.lower()]) if (
        answer != plugin_licences.AUTHOR and licence
        and all(type(n) is int and 0 < n < 1 << 53 for n in numbers) and OWNER.fullmatch(login)) else None
    return dict(
        repository=repository, commit=sha,
        owner=login, owner_type=owner_info.get('type'), ported_from=ported_from,
        description=info.get('description'), stars=info.get('stargazers_count'), archived=bool(info.get('archived')),
        kind=seen['kind'],
        licence=dict(answer=answer, licence=licence, why=why, look=look, found=found, third_party=seen['third_party']),
        copyright=seen['copyright'], dependencies=seen['dependencies'], weights=seen['weights'], models=models, models_to_look_up=left,
        credits=_credit_licences(request, seen['credits']), nodes=seen['nodes'], read_first=guide('plugin-port'), read_first_in_skill='references/plugin-port.md', staged=str(Path(folder).resolve()), skipped=kept.get('skipped') or [], files=seen['files'])
