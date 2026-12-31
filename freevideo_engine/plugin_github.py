"""Install a FreeVideo plugin straight from a GitHub repository.

Only for an address the person pastes into the add panel themselves (the route requires `confirmed`; a share code, a
recipe or a canvas never reaches here). prepare(url) answers what the confirm shows; install(url) installs.

- The address is https://github.com/<owner>/<repo> only (.git or /tree/<ref> allowed): no userinfo, port, query or
  fragment, no other scheme or host.
- One request: https://codeload.github.com/<owner>/<repo>/zip/<ref|HEAD>; at most 3 redirects, each https and to
  github.com or codeload.github.com; no cookies, no credentials, no API, no git. The user's proxy settings apply.
- The commit is the 40 hex characters GitHub writes in the archive's comment; without it nothing is installed.
- The archive is counted as it is read (plugin_install.MOST_BYTES), unpacked by plugin_install's rules with the top
  folder taken off; .git and .github are never installed.
- plugin.json must read (plugin_host.read_manifest) and its id's owner must be the GitHub owner (lower case), so a
  repository cannot take another author's id. An id the registry lists is installed from the registry, never from here.
  The registry's stop switch applies. A plugin already installed is replaced after the person agrees, as by an update: it is
  kept as the previous version (plugin_row_actions), and stays in its place when the new one cannot be put there.
- No automatic updates from the repository: `latest(url)` only tells whether the default branch has moved.
"""
import io
import json
import os
import re
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from . import plugin_host, plugin_install
from .disk_space import ran_out
from .plugin_install import Refused

HOSTS = ('github.com', 'codeload.github.com')
OWNER = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?')
REPO = re.compile(r'[A-Za-z0-9._-]{1,100}')
REF = re.compile(r'[A-Za-z0-9._/-]{1,100}')
COMMIT = re.compile(rb'[0-9a-f]{40}')
REDIRECTS = 3
UNCHECKED = 'not_in_registry'      # what the confirm says one more line about


def parse(url):
    """(owner, repo, ref or None) of a plain GitHub repository address; Refused bad_address for anything else."""
    if not isinstance(url, str) or len(url) > 300 or url != url.strip():
        raise Refused('bad_address')
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != 'https' or parts.netloc != 'github.com' or parts.query or parts.fragment or '@' in url or '\\' in url:
        raise Refused('bad_address')
    path = [p for p in parts.path.split('/') if p]
    if parts.path.endswith('/') and len(path) < 2:
        raise Refused('bad_address')
    if len(path) < 2 or (len(path) > 2 and path[2] != 'tree') or (len(path) == 3) or any(p in ('.', '..') for p in path):
        raise Refused('bad_address')
    owner, repo = path[0], path[1]
    if repo.endswith('.git'):
        repo = repo[:-4]
    ref = '/'.join(path[3:]) or None
    if not OWNER.fullmatch(owner) or not REPO.fullmatch(repo) or repo in ('.', '..') or (ref and (not REF.fullmatch(ref) or '..' in ref)):
        raise Refused('bad_address')
    return owner, repo, ref


class _Hops(urllib.request.HTTPRedirectHandler):
    max_redirections = REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urlsplit(newurl)
        if target.scheme != 'https' or target.hostname not in HOSTS or target.username or target.port not in (None, 443):
            raise urllib.error.URLError('redirect refused')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener():
    return urllib.request.build_opener(_Hops)     # the default handlers: the user's proxy settings; no cookie handler


def _fetch(owner, repo, ref):
    address = 'https://codeload.github.com/%s/%s/zip/%s' % (owner, repo, ref or 'HEAD')
    request = urllib.request.Request(address, headers={'User-Agent': 'FreeVideo'})
    try:
        with _opener().open(request, timeout=plugin_install.FETCH_SECONDS) as answer:
            if urllib.parse.urlsplit(answer.geturl()).hostname not in HOSTS:
                raise Refused('fetch_failed')
            data = answer.read(plugin_install.MOST_BYTES + 1)
    except (OSError, ValueError):
        raise Refused('fetch_failed') from None
    if len(data) > plugin_install.MOST_BYTES:
        raise Refused('bad_archive')
    return data


def _commit(data):
    try:
        comment = zipfile.ZipFile(io.BytesIO(data)).comment
    except (zipfile.BadZipFile, ValueError):
        raise Refused('bad_archive') from None
    found = COMMIT.search(comment or b'')
    if not found or (comment or b'').strip() != found.group(0):
        raise Refused('no_commit')
    return found.group(0).decode()


def _checked(url, fetch=None, pin=None):
    """(owner, repo, data, commit, manifest, work): the archive fetched, unpacked beside the plugins folder and read.
    Everything refused leaves nothing behind."""
    from . import plugin_stop
    if not plugin_stop.github_open():     # the signed list closes it (and nothing is fetched)
        raise Refused('github_closed')
    owner, repo, ref = parse(url)
    if pin is not None:      # what the confirm showed: that very commit is fetched, and must be what comes back
        if not isinstance(pin, str) or not re.fullmatch(r'[0-9a-f]{40}', pin):
            raise Refused('bad_address')
        ref = pin
    data = (fetch or _fetch)(owner, repo, ref)
    commit = _commit(data)
    if pin is not None and commit != pin:
        raise Refused('changed')
    work = plugin_host.root() / plugin_install.STAGING / ('github-%s-%s.%d-%d.part' % (owner.lower(), commit[:12], os.getpid(), time.time_ns()))
    shutil.rmtree(work, ignore_errors=True)
    try:
        plugin_install._unpack(data, work / 'plugin')
        shutil.rmtree(work / 'plugin' / '.github', ignore_errors=True)
        try:
            named = json.loads((work / 'plugin' / 'plugin.json').read_text(encoding='utf-8'))
            the_id = plugin_host.plugin_id(named.get('id')) if isinstance(named, dict) else None
            if the_id is None or '/' not in the_id or plugin_host.BARE.fullmatch(named['id']):
                raise ValueError('id')
            folder = plugin_host.folder_name(the_id)
            plugin_install._place(work / 'plugin', work / folder)          # read_manifest wants the folder named after the id
            manifest = plugin_host.read_manifest(work / folder)
        except (OSError, ValueError, KeyError, TypeError):
            raise Refused('not_a_plugin') from None
        if manifest['id'].split('/')[0].lower() != owner.lower():
            raise Refused('owner_differs')
        stopped = plugin_install.stop_reason(manifest['id'])
        if stopped:
            raise Refused(stopped)
        try:
            listed = plugin_install.index([manifest['id']])
        except Refused:
            raise Refused('no_index') from None
        if manifest['id'] in listed:
            raise Refused('in_registry')
        plugin_install._fits(work / folder)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    return dict(owner=owner, repo=repo, commit=commit, manifest=manifest, work=work, folder=folder)


def prepare(url, fetch=None):
    """What the confirm shows: {id, name, version, commit, installed (this id is already here), unchecked: True}, or a
    Refused reason (bad_address, fetch_failed, bad_archive, bad_files, no_commit, not_a_plugin, owner_differs, in_registry,
    paused, withdrawn, no_index, in_use, github_closed, other_version with its `package`)."""
    got = _checked(url, fetch)
    shutil.rmtree(got['work'], ignore_errors=True)
    manifest = got['manifest']
    return dict(id=manifest['id'], name=manifest.get('name'), version=manifest.get('version'), commit=got['commit'],
                installed=(plugin_host.root() / got['folder']).exists(), unchecked=True)


def install(url, *, confirmed=False, replace=False, commit=None, fetch=None, busy=lambda: False):
    """Install; {installed: id, commit} (restart: true when it replaced one whose code cannot be let go before the next start) or
    {failed: reason}. `confirmed` is the person's yes to the confirm (and the extra line); `replace` their yes to replacing an
    installed one of the same id; `commit` the one prepare showed (the confirm's text is then what is installed: 'changed' when
    the archive's commit is another)."""
    if confirmed is not True:
        return dict(failed='not_confirmed')
    try:
        got = _checked(url, fetch, pin=commit)
    except Refused as refused:
        return dict(failed=refused.reason, **refused.more)
    except (OSError, ValueError):
        return dict(failed='bad_archive')
    manifest, work, folder, commit = got['manifest'], got['work'], got['folder'], got['commit']
    from . import plugin_dev, plugin_mine, plugin_row_actions as rows, plugin_stop
    try:
        if not plugin_stop.github_open():     # shut while the archive came: nothing is put in place
            return dict(failed='github_closed')
        target = plugin_host.root() / folder
        if replace is True and plugin_dev.made_here(target):
            plugin_mine.keep_first(manifest['id'])
        # Other installs wait only while it is put in its place, not while it comes, is looked at or is loaded.
        with plugin_install._lock:
            now, older = time.time(), []
            was_running = rows._runs(manifest['id'])
            with plugin_host.held():        # in its place and its record in one step, for any other program on this computer
                there = target.exists()
                if there and replace is not True:
                    return dict(failed='installed')
                with rows._now_from(manifest['id'], dict(kind='github', url=url, commit=commit)):
                    if there:
                        older = rows._models_of(rows._manifest(rows.previous_folder(manifest['id'])))
                        rows._swap_in(manifest['id'], target, work / folder)
                    else:
                        plugin_install._place(work / folder, target)
                os.utime(target, (now, now))
            rows._let_go(manifest['id'], older)       # of the version before the one kept now
    except plugin_mine.Failed:
        return dict(failed='not_kept')
    except rows.Failed:
        return dict(failed='in_use')
    except Refused as refused:
        return dict(failed=refused.reason)
    except OSError as error:
        return dict(failed=plugin_install._disk(error))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    try:
        plugin_host.set_disabled(manifest['id'], False, apply=not manifest['engine_entry'])
    except OSError as error:
        if not ran_out(error):
            raise       # (with the disk full it is in all the same)
    restart = False
    if was_running:
        restart = rows._after(manifest['id'], manifest, True, busy)['restart']
    elif manifest['engine_entry']:
        plugin_host.load_live(manifest['id'], busy=busy)
    return dict(installed=manifest['id'], commit=commit, **(dict(restart=True) if restart else {}))
