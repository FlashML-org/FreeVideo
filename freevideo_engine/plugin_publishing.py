"""Publishing a plugin from the person's own GitHub account, after one look and one yes.

- The look (prepare) needs no sign-in: what would become public, cleaned by plugin_privacy, and its digest. The digest is
  of the content alone, not of the account, so the look stays good when the person signs in after it.
- Signing in is GitHub's own tool (plugin_github_login). The token reaches every repository of the person's, and a plugin
  runs as the same user as FreeVideo, so it is never written down: in memory only, and gone TOKEN_SECONDS after the sign-in or
  when FreeVideo closes. Publishing does not make that longer, and each one needs its own look and yes. The person's own gh is
  used only after asking.
- publish() uploads exactly what was seen: a public repository <login>/FreeVideo-<name> in that account, one commit per
  version through GitHub's API (no git, nothing of the private history). The first line of the commit says what changed.
- The first time, an issue in the registry asks to list it (its repository and commit, nothing more). The registry fetches
  that commit, checks it, packs and keeps its own copy; what the author changes later touches no version already listed.
  A plugin may also be in a folder of a larger repository of the author's; nothing is
  written into that one: its files have to be there. An update needs no issue: the registry looks at listed repositories by itself. Withdrawing is an issue again.
- Put on GitHub alone (only=True): the same look, yes and repository, and nobody is asked to list it. Such a record has `kept` (the
  tree that went up) and no `version`; publishing it later sends it once more, into the same repository, and then asks.
- What the registry says about it is read from its published files, without a sign-in (review).
Every step can run again after a failure and picks up what is already done. A failure is a Problem with a plain sentence;
never a token, a path or a command.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .plugin_fields import Problem, _folder_names, may_be_listed, plugin_licence, read_fields, usage_of, with_workflow
from . import plugin_fonts, plugin_git, plugin_github_login, plugin_media, plugin_privacy, plugin_registry as registry, plugin_share

REGISTRY = 'FlashML-org/FreeVideo-plugins'
REPOSITORY = re.compile(r'(?!.*\.(?:git|wiki)$)[A-Za-z0-9._-]{1,100}', re.I)      # what GitHub takes for one
EXAMPLE_PICTURE = 'readme/example.jpg'       # of the README FreeVideo writes
# The end of the README FreeVideo writes for a plugin that has none: {0} is the repository's address, {1} the last step, there only with a workflow.
USE = """
## Use with FreeVideo

1. Install FreeVideo for [Windows, macOS, or Linux](https://github.com/FlashML-org/FreeVideo#getting-started).
2. Open **Plugins** in FreeVideo, press **Install** at the top right, paste `{0}`, and press **Install**.
{1}
## 在 FreeVideo 中使用

1. 安装 FreeVideo：[Windows、macOS、Linux](https://github.com/FlashML-org/FreeVideo/blob/main/README.zh-CN.md)。
2. 打开 FreeVideo 的**插件**页，点击右上角的**安装**，粘贴 `{0}`，再点击**安装**。
{2}"""
USE_WORKFLOW = ("3. Open **Canvas**. Under **Workflows** on the left, click the workflow below the plugin's name, put in your own video or image, and press **Generate**.\n",
                '3. 打开**无限画布**，在左侧**工作流**中找到插件名下面的工作流，点击放到画布上，换成自己的视频或图片，再点击**生成**。\n')
REPOSITORY_NAME = 'FreeVideo-'      # a plugin's own repository begins with it, so that a search for plugins finds it
API = 'https://api.github.com'
GITHUB = 'https://github.com'
SERVICE = 'FreeVideo GitHub'
TOKEN = re.compile(r'[A-Za-z0-9_]{20,255}')
RECORD = 'freevideo-publish.json'  # inside the plugin's .git folder: never published
WAIT_SECONDS = 45
TOKEN_SECONDS = 15 * 60
RENEWALS = 3  # new codes after the first expires, before the sign-in stops waiting (about an hour with 15-minute codes)
REVIEW_STATES = ('checking', 'changes', 'person', 'refused')
MOST_CODES = 20
MIT = '''MIT License

Copyright (c) {year} {author}

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
'''


def registry_repo():
    """The registry repository <owner>/<repo>: FREEVIDEO_PLUGIN_REGISTRY (development only: a test registry), else FreeVideo's."""
    value = os.environ.get('FREEVIDEO_PLUGIN_REGISTRY') or ''
    return value if re.fullmatch(r'[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}', value) else REGISTRY


# ------------------------------------------------------------------ GitHub over HTTPS

class _SameHostOnly(urllib.request.HTTPRedirectHandler):
    """A redirect to another host never carries the token (the Authorization header is dropped there), and only https is
    followed."""
    max_redirections = 3

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urlsplit(newurl)
        if target.scheme != 'https':
            raise urllib.error.URLError('redirect refused')
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and target.hostname != urllib.parse.urlsplit(req.full_url).hostname:
            for name in [n for n in new.headers if n.lower() == 'authorization'] + [n for n in new.unredirected_hdrs if n.lower() == 'authorization']:
                new.headers.pop(name, None)
                new.unredirected_hdrs.pop(name, None)
        return new


def http(method, url, *, token=None, body=None, data=None, form=None, content_type=None, timeout=60):
    """(status, decoded JSON or None). Network failures become Problem('offline')."""
    headers = {'Accept': 'application/vnd.github+json', 'User-Agent': 'FreeVideo',
               'X-GitHub-Api-Version': '2022-11-28'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    if form is not None:
        data, headers['Accept'] = urllib.parse.urlencode(form).encode(), 'application/json'
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
    elif body is not None:
        data, headers['Content-Type'] = json.dumps(body).encode(), 'application/json'
    elif data is not None:
        headers['Content-Type'] = content_type or 'application/octet-stream'
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    if os.environ.get('FREEVIDEO_NO_REAL_GITHUB') == '1' and (urllib.parse.urlsplit(url).hostname or '').endswith(('github.com', 'githubusercontent.com')):
        raise Problem('offline', 'A test reached the real GitHub.')    # tests use a fake server; never the real one
    try:
        with urllib.request.build_opener(_SameHostOnly).open(request, timeout=timeout) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as error:
        status, raw = error.code, error.read()
    except (urllib.error.URLError, OSError, TimeoutError):
        raise Problem('offline', 'GitHub is not reachable at the moment.')
    try:
        return status, json.loads(raw) if raw else None
    except ValueError:
        return status, None


class GitHub:
    """ended: called when GitHub no longer takes the token (taken back on its site, or over)."""
    def __init__(self, token, request=http, ended=lambda: None):
        self.token, self.request, self.ended = token, request, ended

    def call(self, method, path, expect=(200, 201), **kw):
        status, value = self.request(method, (path if path.startswith('https://') else API + path), token=self.token, **kw)
        if status == 401:
            self.ended()
            raise Problem('needs_login', 'The GitHub sign-in has expired; sign in again.')
        if status == 403 and isinstance(value, dict) and 'rate limit' in str(value.get('message', '')).lower():
            raise Problem('busy', 'GitHub is limiting requests for a while.')
        if status not in expect:
            raise Problem('github_failed', 'GitHub did not accept the request.', status=status)
        return status, value

    def user(self):
        return self.call('GET', '/user')[1]

    def repository(self, owner, name):
        status, value = self.call('GET', '/repos/%s/%s' % (owner, name), expect=(200, 404))
        return value if status == 200 else None

    def create_repository(self, name, description, homepage):
        status, value = self.call('POST', '/user/repos', expect=(201, 422), body=dict(
            name=name, description=(description or '')[:350], homepage=homepage, has_wiki=False, private=False, auto_init=True))
        if status == 422:
            raise Problem('no_repository_name', 'GitHub did not make the repository.')
        return value

    def head(self, owner, name, branch):
        """The commit the branch is at; None when there is no such branch yet."""
        status, value = self.call('GET', '/repos/%s/%s/git/ref/heads/%s' % (owner, name, branch), expect=(200, 404, 409))
        return value['object']['sha'] if status == 200 and isinstance(value, dict) and 'object' in value else None

    def tree_of(self, owner, name, commit):
        """The id of everything a commit holds; None when GitHub no longer has it."""
        status, value = self.call('GET', '/repos/%s/%s/git/commits/%s' % (owner, name, commit), expect=(200, 404, 409, 422))
        return ((value or {}).get('tree') or {}).get('sha') if status == 200 else None

    def begin(self, owner, name, branch):
        """A first page in a repository that has nothing (GitHub takes no files otherwise); its commit."""
        return self.call('PUT', '/repos/%s/%s/contents/README.md' % (owner, name), body=dict(
            message='Begin', content=base64.b64encode(b'\n').decode(), branch=branch))[1]['commit']['sha']

    def send(self, owner, name, branch, files, message, account, parent, before=lambda commit: None):
        """files as one commit on the branch, after `parent` (the first: after the page GitHub made); its id. Never forced.
        A file GitHub has already is not sent again. before(commit) runs just before the branch moves to it."""
        base = '/repos/%s/%s/git/' % (owner, name)
        there = self.call('GET', base + 'trees/%s?recursive=1' % parent)[1].get('tree') or []
        # Taking away what GitHub runs by itself may need a permission FreeVideo does not ask for.
        runs = any(str(row.get('path')).startswith('.github/workflows/') and row.get('path') not in files for row in there)
        there = {row.get('sha') for row in there if row.get('type') == 'blob'}
        tree = []
        for path, data in sorted(files.items()):
            sha = hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest()
            if sha not in there:
                sent = self.call('POST', base + 'blobs', body=dict(encoding='base64', content=base64.b64encode(data).decode()), timeout=600)[1]
                if sent.get('sha') != sha:
                    raise Problem('github_failed', 'GitHub did not keep a file as it was sent.')
            tree.append(dict(path=path, mode='100644', type='blob', sha=sha))
        kept = Problem('workflows_there', 'The repository has .github/workflows, which FreeVideo may not take away.')
        status, made = self.call('POST', base + 'trees', body=dict(tree=tree), expect=(200, 201, 403, 404, 422) if runs else (200, 201))
        if status not in (200, 201):
            raise kept
        made = made['sha']
        # GitHub's own address for the account: never the person's e-mail.
        who = dict(name=account['login'], email='%d+%s@users.noreply.github.com' % (account['id'], account['login']))
        commit = self.call('POST', base + 'commits', body=dict(message=message, tree=made, parents=[parent],
                                                                author=who, committer=who))[1]['sha']
        before(commit)
        status, _ = self.call('PATCH', base + 'refs/heads/' + branch, body=dict(sha=commit, force=False),
                              expect=(200, 403, 404, 409, 422) if runs else (200, 409, 422))
        if status != 200:
            now = self.head(owner, name, branch)
            if now == parent:        # nobody changed it meanwhile: GitHub does not take this
                raise kept if runs else Problem('github_failed', 'GitHub did not accept the request.', status=status)
            raise Problem('remote_changed', 'The repository has changes FreeVideo did not make, so nothing was sent.', over=now, since=parent)
        return commit

    def ask(self, title, body):
        """The request to the registry: an issue."""
        return self.call('POST', '/repos/%s/issues' % registry_repo(), body=dict(title=title, body=body), expect=(201,))[1]


# ------------------------------------------------------------------ the plugin's own fields (reading them: plugin_fields)

def write_fields(folder, **values):
    """Put sentence and highlights (given by the AI with the publish call) into plugin.json, keeping the rest."""
    manifest = Path(folder) / 'plugin.json'
    values = {k: v for k, v in values.items() if v is not None}
    if not values or not manifest.is_file():
        return
    data = json.loads(manifest.read_text(encoding='utf-8'))
    if all(data.get(k) == v for k, v in values.items()):
        return
    data.update(values)
    manifest.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def write_version(folder, version):
    """Put version in plugin.json and pyproject.toml, keeping everything else as it is."""
    folder = Path(folder)
    manifest = folder / 'plugin.json'
    if manifest.is_file():
        text = manifest.read_text(encoding='utf-8')
        manifest.write_text(re.sub(r'("version"\s*:\s*")[^"]*(")', lambda m: m.group(1) + version + m.group(2), text,
                                   count=1), encoding='utf-8')
    project = folder / 'pyproject.toml'
    if project.is_file():
        text = project.read_text(encoding='utf-8')
        start = text.find('[project]')
        if start >= 0:
            end = text.find('\n[', start + 1)
            end = len(text) if end < 0 else end
            section = re.sub(r'(?m)^(version\s*=\s*")[^"]*(")', lambda m: m.group(1) + version + m.group(2),
                             text[start:end], count=1)
            project.write_text(text[:start] + section + text[end:], encoding='utf-8')


def read_record(folder):
    try:
        return json.loads((plugin_git.git_dir(folder) / RECORD).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def address(record):
    """Where the plugin is on GitHub, its folder there where the repository holds more; None before there is one."""
    at = '/tree/%s/%s' % (urllib.parse.quote(record.get('branch') or 'main'), record['folder']) if record.get('folder') else ''
    return 'https://github.com/%s%s' % (record['repository'], at) if record.get('repository') else None


def write_record(folder, value):
    path = plugin_git.git_dir(folder) / RECORD
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(value, indent=2), encoding='utf-8')
    os.replace(temporary, path)


def pictures_sent(work):
    """For the record: the pictures and videos of the copy that went up. An update asks the person to look at the others."""
    return sorted({one['sha256'] for one in work['pictures']})


def folder_line(record):
    """Where the plugin is inside a repository that holds more than the plugin; its author puts the files there."""
    return 'Folder: %s\n' % record['folder'] if record.get('folder') else ''


# ------------------------------------------------------------------ the publisher

_shared = None


def shared():
    """The one Publisher of this engine (the AI's tools and the page's routes use the same: one sign-in)."""
    global _shared
    if _shared is None:
        from . import plugin_host
        _shared = Publisher(plugin_host.root(), plugin_host.root() / '.publishing')
    return _shared


def set_shared(publisher):
    global _shared
    _shared = publisher


def said_id(files):
    """The id the plugin's description gives it, as it is written there; None when it gives none."""
    try:
        if 'plugin.json' in files:
            said = json.loads(files['plugin.json'])
        else:
            from .plugin_rules import toml
            said = toml(files['pyproject.toml'].decode('utf-8'))['tool']['freevideo']
        return said['id'] if isinstance(said['id'], str) else None
    except (KeyError, TypeError, ValueError):
        return None


def content_digest(plugin_id, shown, files, written=()):
    """What the person said yes to: everything shown and every file, except what only names the account. The id's owner
    changes when they sign in after the look (local/<name> becomes <login>/<name>), and so do the LICENSE and README
    FreeVideo writes itself (`written`); nothing else may."""
    name = plugin_id.split('/')[1].encode()
    rows = {}
    for path, data in files.items():
        if path in written:
            rows[path] = 'written by FreeVideo'
            continue
        if path == 'plugin.json':       # by what it says: the new owner is written with the file laid out afresh
            try:
                said = json.loads(data)
                if isinstance(said, dict) and said.get('id') == plugin_id:
                    said['id'] = name.decode()
                data = json.dumps(said, sort_keys=True, ensure_ascii=False).encode()
            except ValueError:
                pass
        if path == 'pyproject.toml':
            data = data.replace(b'"' + plugin_id.encode() + b'"', b'"' + name + b'"')
        rows[path] = hashlib.sha256(data).hexdigest()
    return hashlib.sha256(json.dumps([name.decode(), shown, rows], sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class Publisher:
    """One per engine. plugins_root: where plugins live (plugin_host.root()); state: a folder for the registry copy."""
    def __init__(self, plugins_root, state, *, request=http, clock=time.time, sign_in=None, works=lambda: ()):
        self.plugins_root, self.state = Path(plugins_root), Path(state)
        self.request, self.clock, self.works = request, clock, works
        self.sign_in = sign_in or plugin_github_login.GitHubLogin(self.state / 'github')
        self.lock = threading.Lock()
        plugin_git.use_store(self.state / 'repos')
        self._token, self._until = None, 0       # in memory only
        self._timer = threading.Timer(0, None)
        self._login = None
        self._account = None

    # ---- sign-in
    def token(self):
        """The token publishing runs with, or None when signed out."""
        if self._token is not None and self.clock() >= self._until:
            self.sign_out()
        return self._token

    def _signed_in(self, token):
        self._login, self._account, self._token, self._until = None, None, token, self.clock() + TOKEN_SECONDS
        self._timer.cancel()
        self._timer = threading.Timer(TOKEN_SECONDS, self._forget, (token,))
        self._timer.daemon = True
        self._timer.start()
        try:
            account = self.account()[1]
        except Problem:
            self._token = None
            raise
        return dict(state='signed_in', login=account['login'])

    def _github(self, token):
        return GitHub(token, self.request, lambda: self._forget(token))

    def _forget(self, token):
        if self._token == token:
            self._token, self._account, self._until = None, None, 0

    def _failed(self, error):
        return Problem(*dict(offline=('offline', 'GitHub is not reachable at the moment.'),
                             unsupported=('unavailable', 'Signing in to GitHub is not available on this computer.')).get(
                                 error.code, ('login_failed', 'The GitHub sign-in did not start.')))

    def theirs(self):
        """The account of a gh the person signed in themselves (asked about before it is used), or None."""
        return self.sign_in.theirs()

    def use_theirs(self):
        """After the person said yes to `theirs`."""
        try:
            return self._signed_in(self.sign_in.use_theirs())
        except plugin_github_login.Failed as error:
            raise self._failed(error) from None

    def account(self):
        token = self.token()
        if not token:
            return None, None
        if self._account is None:
            user = self._github(token).user()
            self._account = dict(id=int(user['id']), login=str(user['login']).lower())
        return token, self._account

    def login_start(self):
        try:
            card = self.sign_in.start()
        except plugin_github_login.Failed as error:
            raise self._failed(error) from None
        self._login = dict(card, renewals=0)
        return dict(card='github_login', expires_in=900, signup_uri=plugin_github_login.SIGN_UP, **card)

    def login_wait(self, seconds=WAIT_SECONDS):
        if self._login is None:
            if self.token():
                return dict(state='signed_in', login=self.account()[1]['login'])
            raise Problem('needs_login', 'Start the GitHub sign-in first.')
        state, token = self.sign_in.wait(min(seconds, WAIT_SECONDS))
        if state == 'signed_in':
            return self._signed_in(token)
        if state == 'waiting':
            return dict(state='waiting', again=True)
        renewals, self._login = self._login['renewals'] + 1, None
        if state == 'expired' and renewals <= RENEWALS:
            # An expired code is replaced by a new one, which the sign-in card shows (and copies) by itself.
            card = self.login_start()
            self._login['renewals'] = renewals
            return dict(state='waiting', again=True, renewed=True, user_code=card['user_code'])
        if state in ('expired', 'declined'):
            return dict(state=state)
        raise Problem('offline', 'GitHub did not answer the sign-in request.')

    def login_cancel(self):
        self._login = None
        self.sign_in.cancel()

    def sign_out(self):
        """Forgets the token here. The person's own gh stays signed in."""
        self.login_cancel()
        self._timer.cancel()
        self._token, self._account, self._until = None, None, 0

    # ---- the plugin folder
    def _there(self, plugin_id, login=None):
        """The plugin's folder: <owner>__<name>, or <name> when the owner is the signed-in login."""
        if not isinstance(plugin_id, str) or not registry.ID.fullmatch(plugin_id):
            raise Problem('no_plugin', 'There is no plugin with that name here.')
        folder = next((f for f in (self.plugins_root / n for n in _folder_names(plugin_id, login)) if f.is_dir()), None)
        if folder is None:
            raise Problem('no_plugin', 'There is no plugin with that name here.')
        return folder

    def folder(self, plugin_id, login=None):
        """The plugin's folder with its versions, for a step the person asked for."""
        folder = self._there(plugin_id, login)
        try:        # every such step starts here, so a computer without git is told so and none of them breaks off
            plugin_git.ensure_repository(folder)
        except plugin_git.GitMissing:
            try:
                here = plugin_git.fetch()
            except Exception as error:   # noqa: BLE001 - whatever stopped the download, there is no git here
                logging.getLogger(__name__).warning('Git could not be brought for publishing (%s).', type(error).__name__)
                here = False
            if not here:
                raise Problem('git_missing', 'Publishing needs Git, which is not on this computer.') from None
            plugin_git.ensure_repository(folder)
        return folder

    def _own(self, plugin_id, login):
        """Only the signed-in account's own ids can be published or withdrawn from here."""
        if not isinstance(plugin_id, str) or not registry.ID.fullmatch(plugin_id):
            raise Problem('no_plugin', 'There is no plugin with that name here.')
        if plugin_id.split('/')[0] != login:
            raise Problem('not_owner', 'This plugin belongs to another GitHub account; only its owner can publish it.')

    def status(self, plugin_id=None):
        token = self.token()
        out = dict(signed_in=bool(token), plugins_folder=str(self.plugins_root))   # where a new plugin's folder goes
        if token:
            try:
                out['login'] = self.account()[1]['login']
            except Problem as problem:
                out.update(signed_in=False, problem=problem.code)
        if plugin_id is None:
            return out
        folder = self._there(plugin_id, out.get('login'))
        fields, record = read_fields(folder, out.get('login')), read_record(folder)
        published = record.get('version')
        try:
            plugin_git.ensure_repository(folder)
            versions = len(plugin_git.versions(folder))
        except plugin_git.GitMissing:      # only looked at: git is brought when something is to be published (folder)
            versions = 0
        out.update(id=plugin_id, version=fields['version'], published=published, withdrawn=bool(record.get('withdrawn')),
                   versions=versions, share_link=plugin_share.shared(plugin_id, address(record)) if published else None)
        if published and versions:
            out['changed'] = plugin_git.git(folder, 'rev-parse', plugin_git.PRIVATE + '^{tree}').strip() != record.get('private_tree')
            request = record.get('request') or {}
            if isinstance(request.get('url'), str) and request['url']:
                out['review_url'] = request['url']       # the page where the registry's check can be followed
            try:
                said = self.review(plugin_id, record)
            except Problem:             # not read now: what it said last about this very commit stands, and nothing is kept
                said = self._said_last(record)
            else:
                self._keep_answer(folder, record.get('commit'), said)
            out.update(said)
        return out

    @staticmethod
    def _said_last(record):
        last, version = record.get('said'), record.get('version')
        if isinstance(last, dict) and last.get('commit') == record.get('commit') and isinstance(last.get('answer'), dict):
            return dict(last['answer'])
        if record.get('listed_version') == version:
            return dict(review='listed', discover=False, **({'listed_as': record['listed_as']} if record.get('listed_as') else {}))
        return dict(review='closed', discover=False) if record.get('closed_version') == version else dict(review='open', state='checking', discover=False)

    def _keep_answer(self, folder, commit, said):
        """Keep what the registry said about this version (listed, not taken, or what it waits for) in the record,
        for the creator's page, which reads this computer's record and never waits on the network. Skipped while a
        publish holds the lock: the next ask keeps it."""
        key, listed_as = dict(listed='listed_version', closed='closed_version').get(said['review']), said.get('listed_as')
        if not self.lock.acquire(blocking=False):
            return
        try:
            record = read_record(folder)
            # The last answer replaces an earlier one: one not taken can be sent again or listed after all.
            answer = {k: v for k, v in record.items() if k not in ('listed_version', 'closed_version', 'listed_as')}
            if key:
                answer[key] = record.get('version')
            if listed_as:
                answer['listed_as'] = listed_as
            answer['said'] = dict(commit=commit, answer=said)
            if record.get('version') and record.get('commit') == commit and answer != record:     # not about something sent since
                write_record(folder, answer)
        finally:
            self.lock.release()

    def review(self, plugin_id, record):
        """What the registry says about the commit last sent, read without a sign-in. review: 'listed' when the signed list
        has that commit (listed_as: the version it is there as; waits_until: people who have it get it from then), 'closed' when it was not taken, else 'open'. While open,
        `state` is checking, changes (codes: what to put right, [{code, file?, line?, package?, most?}]) or person (someone looks at it).
        discover: whether Discover shows it now (listed, not withdrawn, not kept to search only, past any watch time;
        open_from: when that watch time ends, until then).
        Problem offline when the list, or the registry's word on one not in it, could not be read: that is no answer."""
        entry = self.published_entry(plugin_id)
        commit = record.get('commit')
        row = next((r for r in (entry or {}).get('versions') or [] if isinstance(r, dict) and commit and r.get('commit') == commit), None)
        if entry is not None and row is not None and not registry.removed(entry):
            watch = entry.get('watch_until')
            watching = isinstance(watch, str) and registry.STAMP.fullmatch(watch) and \
                time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(self.clock())) < watch
            hold = row.get('hold_until')
            held = isinstance(hold, str) and registry.STAMP.fullmatch(hold) and \
                time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(self.clock())) < hold
            return dict(review='listed', listed_as=row.get('version'), **({'waits_until': hold} if held else {}), **({'open_from': watch} if watching else {}),
                        discover=bool('withdrawn' not in entry and entry.get('discover', True) is not False and not watching))
        said = self.published_status(plugin_id)
        if not isinstance(said, dict) or said.get('commit') != commit or said.get('state') not in REVIEW_STATES:
            return dict(review='open', state='checking', discover=False)     # the registry has not said anything about it yet
        if said['state'] == 'refused':
            return dict(review='closed', discover=False)
        found = said.get('codes')
        codes = [c for c in map(registry.finding, found if isinstance(found, list) else []) if c][:MOST_CODES]
        return dict(review='open', state=said['state'], discover=False, **({'codes': codes} if codes else {}))

    def published_entry(self, plugin_id):
        """The plugin's entry in the signed list as this computer reads it now; None when it is not listed. Problem offline when the list
        could not be read."""
        from . import plugin_install
        try:
            return plugin_install.index([plugin_id]).get(plugin_id)
        except plugin_install.Refused:
            raise Problem('offline', 'The plugin list is not reachable at the moment.') from None

    def entry_if_read(self, plugin_id):
        """published_entry, None also when the list could not be read: publishing goes on without it, and the registry judges."""
        try:
            return self.published_entry(plugin_id)
        except Problem:
            return None

    def published_status(self, plugin_id):
        """The registry's word on a request, from its published files (not signed: it is shown, nothing runs by it); None when it said
        nothing yet. Problem offline when that could not be read."""
        from . import plugin_install
        try:
            return plugin_install.registry_status(plugin_id)
        except plugin_install.Refused:
            raise Problem('offline', 'The plugin list is not reachable at the moment.') from None

    # ---- what would be public
    def prepare(self, plugin_id, *, readme=None, notes=None, update=False, sentence=None, highlights=None,
                only=False, repository=None):
        """The confirmation card's content and its digest. Signed out: without the account's name and the repository's
        address, and with the digest it still has once signed in. `only`: to go on GitHub and not to the list, in a repository of
        the name `repository` when the person gave one."""
        token, account = self.account()
        login = account['login'] if account else None
        if account:
            self._own(plugin_id, login)
        folder = self.folder(plugin_id, login)
        if account and read_record(folder).get('owner') not in (None, account['id']):
            raise Problem('not_owner', 'This plugin was published from another GitHub account; only that account can publish it.')
        record = read_record(folder)
        if update and not record.get('version'):
            raise Problem('not_published', 'This plugin has not been published yet.')
        if only and record.get('version'):        # sent there, the registry would take it for an update
            raise Problem('already_published', 'This plugin is in the plugin list already: publish an update instead.')
        if isinstance(readme, str) and readme.strip():
            (folder / 'README.md').write_text(readme.strip() + '\n', encoding='utf-8')
        if highlights is not None and registry.highlights_problem(highlights):
            raise Problem('bad_highlights', registry.highlights_problem(highlights).capitalize() + '.')
        write_fields(folder, sentence=sentence.strip() if isinstance(sentence, str) and sentence.strip() else None,
                     highlights=highlights)
        plugin_git.save_version(folder, 'Changes before publishing')
        fields = read_fields(folder, login)
        published = record.get('version')
        tree = plugin_git.git(folder, 'rev-parse', plugin_git.PRIVATE + '^{tree}').strip()
        if published and tree == record.get('private_tree') and not record.get('withdrawn'):
            raise Problem('nothing_new', 'Nothing has changed since it was published.')
        if only and tree == record.get('kept') and self._still_there(token, login, record):
            raise Problem('nothing_new', 'Nothing has changed since it was put on GitHub.')
        led = plugin_privacy.missed(folder, plugin_git.links(folder), fields['named'])
        if led:      # it would go up as a text that says where it leads here, and nobody else has the file
            raise Problem('unreadable_files', 'These are links, and the files they lead to do not go out with them: put the files themselves in '
                          'their place.', files=led)
        files = plugin_git.tracked_files(folder)
        author, written = login, set()
        if not any(name.upper().startswith(('LICENSE', 'LICENCE', 'COPYING')) for name in files):
            if fields['licence'] and fields['licence'].strip().upper() != 'MIT':   # a licence named but its text not here: never a different one
                raise Problem('licence_file_missing', 'The plugin names the licence %s but has no LICENSE file with its text.' % fields['licence'])
            files['LICENSE'] = MIT.format(year=time.gmtime(self.clock()).tm_year, author=author or '').encode()
            written.add('LICENSE')
        licence = plugin_licence(fields['licence'], files)
        if not only:        # what the list takes is the list's to say; the person's own repository is theirs
            may_be_listed(licence)
        if 'README.md' not in files:
            picture = None
            if (only or record.get('kept')) and EXAMPLE_PICTURE not in files:       # what its last try made of a picture; the person sees it before it goes up
                from . import plugin_making
                picture = plugin_making.example(plugin_id)
            if picture:
                files[EXAMPLE_PICTURE] = picture
                written.add(EXAMPLE_PICTURE)
            shown = next((path for path in (EXAMPLE_PICTURE, fields['example'].get('poster'), 'preview.webp', 'preview.png') if path in files), None)
            files['README.md'] = ('# %s\n\n%s\n\n%sA FreeVideo plugin.\n' % (
                fields['name'], fields['sentence'] or '', '![](%s)\n\n' % urllib.parse.quote(shown) if shown else '')).encode()
            written.add('README.md')
        wrong, fonts = plugin_fonts.problems(files, fields['fonts'], words=plugin_privacy.this_computer(), emails=plugin_git.own_emails())
        if wrong:
            from .agent.canvas_words import plain       # the sentence reaches an assistant, and a file may be named anything
            raise Problem('bad_fonts', 'A font of this plugin cannot be published: %s.' % '; '.join(plugin_fonts.sentence(dict(one, file=plain(one['file']))) for one in wrong[:5]),
                          files=sorted({one['file'] for one in wrong}), fonts=[plugin_fonts.told(one) for one in wrong[:5]])
        # By the id its description says, not by who is signed in: what they look at before they sign in is what goes out after.
        scan = plugin_privacy.clean(files, written=written, account=plugin_id, works=tuple(self.works() or ()), declared=fields['named'],
                                    whole={row[key] for row in fields['fonts'] for key in ('file', 'text')},
                                    public=[said_id(files) or plugin_id.split('/')[1], *(fields['domains'] or ()), *(one if isinstance(one, str) else one[0] or '' for one in
                                                                                    (fields['based_on'], fields['ported_from']) if one)])
        if scan['secrets']:
            raise Problem('key_in_files', 'These files contain a key, a token or a password. Nothing was published.',
                          files=scan['secrets'])
        if scan['refused']:
            raise Problem('unreadable_files', 'The plugin uses files that cannot be published: of a kind that is never '
                          'published, or that cannot be checked for personal information.', files=scan['refused'])
        fields = self._as_it_goes(fields, files, scan['files'], login)
        missing = [kind for kind, path in fields['example'].items() if path not in scan['files']]
        if missing:
            raise Problem('example_missing', 'The example %s is not among the plugin files.' % missing[0])
        from . import plugin_usage
        # All of them at once: the assistant is asked to put it right only once.
        unshown = [path for path in (fields['usage'] or {}).get('pictures', []) if not (data := scan['files'].get(path))
                   or len(data) > plugin_usage.MOST or plugin_usage.kind_of(data) is None]
        if unshown:
            raise Problem('bad_usage', 'These pictures of how to use it cannot be shown: %s. Each has to be a PNG, JPEG or WebP file in '
                          'the plugin folder, at most 2 MB and %d pixels a side.' % (', '.join(unshown), plugin_usage.MOST_PX), files=unshown)
        from . import plugin_workflows
        with_workflow(fields, scan['files'])
        wrong = plugin_workflows.problems(folder, plugin_id)
        if wrong:
            from .agent.canvas_words import plain
            raise Problem('bad_workflows', 'An example workflow of this plugin cannot be published: %s.' % '; '.join(plain('%s: %s' % one[:2], 200) for one in wrong[:5]))
        from . import plugin_skills
        wrong = plugin_skills.problems(folder, plugin_skills.declared(folder))
        if wrong:
            raise Problem('bad_skills', 'A writing style of this plugin cannot be published: %s.' % '; '.join('%s: %s' % one[:2] for one in wrong[:5]))
        name = self._repository_name(self._github(token), login, plugin_id, record, repository if only else None) if account else None
        if name and 'README.md' in written:       # the repository has its name only now, and nothing of its address is taken for a person's
            steps = USE_WORKFLOW if plugin_workflows.declared(folder) else ('', '')
            scan['files']['README.md'] += USE.format('%s/%s/%s' % (GITHUB, author, name), *steps).encode()
        preview = dict(
            card='plugin_publish', id=plugin_id, name=fields['name'], sentence=fields['sentence'],
            highlights=fields['highlights'] or [], usage=fields['usage'],
            version=fields['version'], update=bool(published), author=author, licence=licence,
            permissions=fields['permissions'], repository='%s/%s/%s' % (GITHUB, author, name) if name else None,
            files=[dict(path=p, bytes=len(d)) for p, d in sorted(scan['files'].items())],
            removed=scan['removed'], left_out=scan['dropped'], media=scan['media'], example=fields['example'], notes=notes or '', **(dict(fonts=fonts) if fonts else {}), **(dict(only=repository or True) if only else {}))
        shown = {k: v for k, v in preview.items() if k not in ('id', 'author', 'repository', 'files')}
        digest = content_digest(plugin_id, shown, scan['files'], written)
        if only:            # under another name it is another yes; this says that nothing else is different
            preview['content'] = content_digest(plugin_id, dict(shown, only=True), scan['files'], written)
        preview['digest'] = digest
        pictures = [dict(one, file=path, sha256=hashlib.sha256(one['data']).hexdigest())
                    for path in scan['media'] for one in plugin_media.shown(path, scan['files'][path])]
        return preview, dict(folder=folder, pictures=pictures, before=[] if record.get('withdrawn') else record.get('pictures') or [], fields=fields, files=scan['files'], written=written, tree=tree, token=token, account=account,
                             repository=name, notes=notes or '')

    @staticmethod
    def _as_it_goes(fields, files, cleaned, login):
        """The fields as they go up, with what is private taken out of them: what the person looks at is what others see. A description
        that cannot be used without its private part is not published."""
        names = [name for name in ('plugin.json', 'pyproject.toml') if name in cleaned]
        if all(cleaned[name] == files[name] for name in names):
            return fields
        with tempfile.TemporaryDirectory() as directory:
            copy = Path(directory) / registry.folder_name(fields['id'])
            copy.mkdir()
            for name in names:
                (copy / name).write_bytes(cleaned[name])
            try:
                left = read_fields(copy, login)
            except (Problem, TypeError, ValueError, AttributeError):
                left = None
        if left is None or any(left[key] != fields[key] for key in ('id', 'version', 'permissions', 'domains', 'example', 'icon', 'based_on', 'ported_from')):
            raise Problem('unreadable_files', 'plugin.json holds personal information in a place the plugin needs, so it cannot be taken out of it.',
                          files=['plugin.json' if 'plugin.json' in names else 'pyproject.toml'])
        return left

    def _still_there(self, token, login, record):
        owner, _, name = str(record.get('repository') or '').partition('/')
        return not login or owner == login and self._github(token).repository(owner, name) is not None

    def publish(self, plugin_id, *, confirm, readme=None, notes=None, update=False, sentence=None, highlights=None):
        """confirm(preview) returns when the person approved this exact preview and raises otherwise."""
        with self.lock:
            preview, work = self.prepare(plugin_id, readme=readme, notes=notes, update=update, sentence=sentence,
                                         highlights=highlights)
            confirm(preview)
            return self._upload(plugin_id, preview, work)

    def _upload(self, plugin_id, preview, work, over=None):
        """over: the commit made elsewhere that the person chose to publish on top of (remote_changed named it)."""
        only = bool(preview.get('only'))
        folder, fields, account = work['folder'], work['fields'], work['account']
        if not account:
            raise Problem('needs_login', 'Sign in to GitHub first.')
        login, name = account['login'], work['repository']
        entry = self.entry_if_read(plugin_id)
        if entry is not None and account['id'] not in registry.owner_ids(entry):
            raise Problem('name_published_by_other', 'A plugin with this name is already published by someone else; rename it first.')
        hub, record = self._github(work['token']), read_record(folder)
        if record.get('folder') and not only:
            return self._ask_only(plugin_id, hub, work, entry, record)
        where = '%s/%s' % (login, name)
        if record.get('sending') and bool(record['sending'].get('only')) == only and record.get('repository') == where and \
                hub.head(login, name, record['sending']['branch']) == record['sending']['commit']:
            # GitHub took it and only its answer was lost.
            record = dict(record, commit=record['sending']['commit'], sent_tree=record['sending']['tree'], pictures=record['sending'].get('pictures') or [])
        record.pop('sending', None)
        if record.get('sent_tree') != work['tree'] or record.get('repository') != where or not record.get('commit'):
            found = hub.repository(login, name)
            if found is None:
                found = hub.create_repository(name, fields['sentence'], plugin_share.link(plugin_id) if plugin_share.PAGES_UP and not only else '')      # the link leads to the list
                # The repository is this plugin's from the moment it is made: a retry after the network went away uses it,
                # it never makes a second one. `begun` is the page GitHub put into it.
                record = dict(record, repository=where, begun=hub.head(login, name, found.get('default_branch') or 'main'))
                for stale in ('commit', 'sent_tree'):
                    record.pop(stale, None)
                write_record(folder, record)
            branch = found.get('default_branch') or 'main'
            now, mine = hub.head(login, name, branch), record.get('commit') if record.get('repository') == where else None
            if now is not None and now not in (mine, record.get('begun')):
                # Someone changed this repository since FreeVideo last sent to it. Never forced: with the person's word for
                # exactly that commit this copy comes after it, so what it replaces stays in the repository's history. Undone
                # there, it holds what FreeVideo last sent: nothing to replace, nothing to ask.
                undone = mine and hub.tree_of(login, name, mine)
                if now != over and not (undone and undone == hub.tree_of(login, name, now)):
                    raise Problem('remote_changed', 'The repository has changes FreeVideo did not make, so nothing was sent.', over=now, since=mine)
                mine = now
            if now is None:
                now = hub.begin(login, name, branch)
                record = dict(record, repository=where, begun=now)
                write_record(folder, record)
            said = ' '.join(registry.plain_text(work['notes'] or '').split())[:registry.MOST_NOTES]
            commit = hub.send(login, name, branch, work['files'], said or ('Update' if mine else 'First version'), account, now,
                              lambda commit: write_record(folder, dict(record, sending=dict(commit=commit, tree=work['tree'], branch=branch, pictures=pictures_sent(work), **(dict(only=True) if only else {})))))
            record = dict(record, repository=where, commit=commit, sent_tree=work['tree'], pictures=pictures_sent(work))
            write_record(folder, record)
        if only:
            # No sent_tree: what is published later goes up again, with a page that says where to install it.
            write_record(folder, dict({k: v for k, v in record.items() if k not in ('begun', 'sent_tree', 'folder', 'branch')}, kept=work['tree']))
            return dict(repository=where)
        if self.must_ask(entry, record):
            asked = hub.ask(*self.request_text(plugin_id, record))
            record['request'] = dict(number=asked.get('number'), url=asked.get('html_url'))
        record = self.submitted(folder, record, fields['version'], account, work['tree'])
        return dict(published=fields['version'], share_link=plugin_share.shared(plugin_id, address(record)), review='open', repository=where,
                    review_url=(record.get('request') or {}).get('url'))

    def _ask_only(self, plugin_id, hub, work, entry, record):
        """A plugin in a folder of its author's repository: nothing is ever written there. Its files have to be there already."""
        from . import plugin_by_hand
        login, name = record['repository'].split('/')
        branch = (hub.repository(login, name) or {}).get('default_branch') or record.get('branch') or 'main'
        commit = hub.head(login, name, branch)
        differ = plugin_by_hand.differences(hub, login, name, commit, record['folder'], plugin_by_hand.laid_out(work), work['written'])
        if differ:
            raise Problem('files_differ', 'The files on GitHub are not the ones in the folder.', files=differ)
        record = dict(record, branch=branch, commit=commit, sent_tree=work['tree'])
        if self.must_ask(entry, record):
            asked = hub.ask(*self.request_text(plugin_id, record))
            record['request'] = dict(number=asked.get('number'), url=asked.get('html_url'))
        record['pictures'] = pictures_sent(work)
        self.submitted(work['folder'], record, work['fields']['version'], work['account'], work['tree'])
        return dict(published=work['fields']['version'], share_link=plugin_share.shared(plugin_id, address(record)), review='open', repository=record['repository'],
                    review_url=(record.get('request') or {}).get('url'))

    @staticmethod
    def must_ask(entry, record):
        """Whether the registry has to be asked (an issue); it finds an update of a listed plugin by itself."""
        again = record.get('closed_version') or record.get('withdrawn')
        return bool(entry is None and (again or not record.get('request')) or (entry is not None and 'withdrawn' in entry))

    @staticmethod
    def request_text(plugin_id, record):
        return 'Add %s' % plugin_id, 'Kind: add\nRepository: %s/%s\nCommit: %s\n%s' % (GITHUB, record['repository'], record['commit'], folder_line(record))

    def submitted(self, folder, record, version, account, tree):
        """The record of what was just sent to the registry."""
        record = dict(record, version=version, owner=account['id'], private_tree=tree,
                      published_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(self.clock())))
        for stale in ('begun', 'kept', 'asking', 'withdrawn', 'listed_version', 'closed_version'):     # a new submission is waiting again
            record.pop(stale, None)
        write_record(folder, record)
        return record

    def unpublish(self, plugin_id, *, confirm):
        with self.lock:
            token, account = self.account()
            if not account:
                raise Problem('needs_login', 'Sign in to GitHub first.')
            self._own(plugin_id, account['login'])
            folder = self.folder(plugin_id, account['login'])
            record = read_record(folder)
            if not record.get('version'):
                raise Problem('not_published', 'This plugin has not been published.')
            if record.get('withdrawn'):
                return dict(withdrawn=True)
            preview = dict(card='plugin_unpublish', id=plugin_id, name=read_fields(folder, account['login'])['name'])
            preview['digest'] = hashlib.sha256(json.dumps(preview, sort_keys=True).encode()).hexdigest()
            confirm(preview)
            asked = self._github(token).ask('Withdraw %s' % plugin_id, 'Kind: withdraw\nRepository: %s/%s\nPlugin: %s\n%s' % (
                GITHUB, record.get('repository'), plugin_id, folder_line(record)))
            write_record(folder, dict(record, withdrawn=True, request=dict(number=asked.get('number'), url=asked.get('html_url'))))
            return dict(withdrawn=True, review='open')

    # ---- the registry
    def _repository_name(self, hub, login, plugin_id, record, asked=None):
        """The repository this plugin goes to: FreeVideo-<name> when it is the one FreeVideo made for this very plugin
        (this computer's record names it AND its plugin.json says this id), or empty, or does not exist; otherwise the
        next free FreeVideo-<name>-2, -3 ...: a repository of the person's own is never written to. GitHub takes names that
        differ in capitals for one, so a repository made as freevideo-<name> is found too, and keeps its name. `asked`: the name the
        person gave; one that is not free is said, never numbered. A name they gave before is looked at first."""
        base, told = REPOSITORY_NAME + plugin_id.split('/')[1], record.get('repository') or ''
        owner, _, given = told.partition('/')
        if owner.lower() != login.lower() or re.fullmatch(re.escape(base) + r'(-[2-9])?', given, re.I):
            given = None
        if asked is not None and not (isinstance(asked, str) and REPOSITORY.fullmatch(asked) and asked.strip('.')):
            raise Problem('bad_repository_name', 'A repository name has letters, digits, hyphens, dots and underscores only, at most 100.')
        for name in [asked] if asked else [*([given] if given else []), base, *('%s-%d' % (base, number) for number in range(2, 10))]:
            found = hub.repository(login, name)
            if found is None:
                return name
            branch, mine = found.get('default_branch') or 'main', told.lower() == ('%s/%s' % (login, name)).lower()
            name = told.split('/')[1] if mine else name
            if mine and record.get('begun') and record['begun'] == hub.head(login, name, branch):
                return name                       # made for it a moment ago, nothing sent yet
            status, listing = hub.call('GET', '/repos/%s/%s/contents/' % (login, name), expect=(200, 404))
            if status == 404 or listing == []:
                return name                       # empty: nothing there to lose
            status, found = hub.call('GET', '/repos/%s/%s/contents/plugin.json?ref=%s' % (login, name, branch), expect=(200, 404))
            same = False
            if status == 200 and isinstance(found, dict):
                try:
                    # uploaded by hand before the account was known: local/<name>
                    same = json.loads(base64.b64decode(found.get('content') or '')).get('id') in (plugin_id, 'local/' + plugin_id.split('/')[1])
                except (ValueError, TypeError):
                    same = False
            if same and mine:
                return name
        if asked:
            raise Problem('repository_taken', 'There is already a repository of that name in the account.')
        raise Problem('no_repository_name', 'No free repository name was found for this plugin.')
