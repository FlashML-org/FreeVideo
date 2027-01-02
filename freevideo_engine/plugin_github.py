"""Install a FreeVideo plugin straight from a GitHub repository.

Only for an address the person pastes into the add panel themselves (the route requires `confirmed`; a share code, a
recipe or a canvas never reaches here). prepare(url) answers what the confirm shows; install(url) installs.

- The address is https://github.com/<owner>/<repo> only (.git, /tree/<ref> or /tree/<ref>/<folder> allowed): no userinfo, port,
  query or fragment, no other scheme or host.
- The plugin is the folder the address names, else the top one. Where that is no plugin: what the branch `freevideo` (BRANCH) has at
  its top, for a project whose plugin is put together from several places; else the only plugin.json in a folder of it.
- The archive is https://codeload.github.com/<owner>/<repo>/zip/<ref|HEAD>; at most 3 redirects, each https and to
  github.com or codeload.github.com; no cookies, no credentials, no API, no git. The user's proxy settings apply.
- The commit is the 40 hex characters GitHub writes in the archive's comment; without it nothing is installed.
- The archive is counted as it is read (plugin_install.MOST_BYTES), unpacked by plugin_install's rules with the top
  folder taken off; .git and .github are never installed.
- plugin.json must read (plugin_host.read_manifest) and its id's owner must be the GitHub owner (lower case), so a
  repository cannot take another author's id; `freevideo` is the owner of FreeVideo's own account there (freevideos). An id the registry
  lists is installed from the registry, never from here.
  The registry's stop switch applies. A plugin already installed is replaced after the person agrees, as by an update: it is
  kept as the previous version (plugin_row_actions), and stays in its place when the new one cannot be put there.
- Nothing is updated by itself: newest(source) asks GitHub, from this computer, what the repository has now; update() puts that in when the
  person presses the key, and asks again where it may do more.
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

from . import plugin_host, plugin_install, plugin_registry
from .disk_space import ran_out
from .plugin_install import Refused

HOSTS = ('github.com', 'codeload.github.com')
OWNER = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?')
REPO = re.compile(r'[A-Za-z0-9._-]{1,100}')
REF = re.compile(r'[A-Za-z0-9._/-]{1,100}')
COMMIT = re.compile(rb'[0-9a-f]{40}')
REDIRECTS = 3
BRANCH = 'freevideo'
DEEPEST = 8            # parts of an address behind /tree/, each of which may be where the branch's name ends
MOST_REFS, MOST_MANIFEST = 4 * 1024 * 1024, 256 * 1024
LOOK_SECONDS = 15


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


class _NoRef(Refused):
    """GitHub has no such branch, tag or commit there (or no such repository)."""


def freevideos(url):
    """Whether the address is of a repository of FreeVideo's own account, which alone may use the owner `freevideo`."""
    from .plugin_registry import OFFICIAL_ACCOUNT
    try:
        return parse(url)[0].lower() == OFFICIAL_ACCOUNT['login'].lower()
    except Refused:
        return False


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
    except urllib.error.HTTPError as error:
        raise (_NoRef if error.code == 404 else Refused)('fetch_failed') from None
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


def _named(folder):
    """Whether a folder has a plugin.json that names an author and a plugin."""
    try:
        value = json.loads((folder / 'plugin.json').read_text(encoding='utf-8'))
        return isinstance(value, dict) and isinstance(value.get('id'), str) and '/' in value['id']
    except (OSError, ValueError, RecursionError):
        return False


def _only(top):
    """The one folder under `top`, three deep at most, that has a plugin ('a/b'); None for none or several."""
    found = [path.parent for pattern in ('*', '*/*', '*/*/*') for path in top.glob(pattern + '/plugin.json')
             if not any(part.startswith('.') or part in ('node_modules', 'tests') for part in path.relative_to(top).parts) and _named(path.parent)]
    return found[0].relative_to(top).as_posix() if len(found) == 1 else None


def _place_of(at):
    """(ref or None, folder or '') as prepare() gave them and the page or a record gives them back; Refused when they cannot be those."""
    ref, folder = (at.get('ref') or None, at.get('folder') or '') if isinstance(at, dict) else (None, '')
    for text in (ref, folder):
        if text and (not isinstance(text, str) or len(text) > 300 or any(part in ('', '.', '..') for part in text.split('/')) or '\\' in text or ':' in text):
            raise Refused('bad_address')
    return ref, folder


def _brought(owner, repo, path, fetch, work):
    """(commit, ref, folder) of the plugin an address names, its archive unpacked in `work`/plugin."""
    def unpack(data):
        commit = _commit(data)
        shutil.rmtree(work / 'plugin', ignore_errors=True)
        plugin_install._unpack(data, work / 'plugin')
        return commit
    if path is not None:
        parts = path.split('/')
        if len(parts) > DEEPEST:
            raise Refused('bad_address')
        for n in range(1, len(parts) + 1):      # main/tools/clock: git has no branch `main` beside a `main/tools`
            try:
                data = fetch(owner, repo, '/'.join(parts[:n]))
            except _NoRef:
                if n == len(parts):
                    raise
                continue
            return unpack(data), '/'.join(parts[:n]), '/'.join(parts[n:])
    commit = unpack(fetch(owner, repo, None))
    if (work / 'plugin' / 'plugin.json').is_file():
        return commit, None, ''
    folder = _only(work / 'plugin')
    try:
        data = fetch(owner, repo, BRANCH)
    except _NoRef:
        return commit, None, folder or ''
    other = zipfile.ZipFile(io.BytesIO(data)).namelist() if zipfile.is_zipfile(io.BytesIO(data)) else []
    if any(name.count('/') == 1 and name.endswith('/plugin.json') for name in other):
        return unpack(data), BRANCH, ''
    return commit, None, folder or ''


def _checked(url, fetch=None, pin=None, at=None):
    """(owner, repo, commit, ref, folder in it, manifest, work): the archive fetched, unpacked beside the plugins folder and read.
    `pin`, `at`: the commit and the place in it that the confirm or a look for updates found. Everything refused leaves nothing behind."""
    from . import plugin_stop
    if not plugin_stop.github_open():     # the signed list closes it (and nothing is fetched)
        raise Refused('github_closed')
    owner, repo, path = parse(url)
    fetch = fetch or _fetch
    if pin is not None:      # what the confirm showed: that very commit is fetched, and must be what comes back
        if not isinstance(pin, str) or not re.fullmatch(r'[0-9a-f]{40}', pin):
            raise Refused('bad_address')
    work = plugin_host.root() / plugin_install.STAGING / ('github-%s.%d-%d.part' % (owner.lower(), os.getpid(), time.time_ns()))
    shutil.rmtree(work, ignore_errors=True)
    try:
        if pin is not None:
            ref, inside = _place_of(at)
            data = fetch(owner, repo, pin)
            commit = _commit(data)
            if commit != pin:
                raise Refused('changed')
            plugin_install._unpack(data, work / 'plugin')
        else:
            commit, ref, inside = _brought(owner, repo, path, fetch, work)
        top = work / 'plugin' / inside
        shutil.rmtree(top / '.github', ignore_errors=True)
        try:
            named = json.loads((top / 'plugin.json').read_text(encoding='utf-8'))
            the_id = plugin_host.plugin_id(named.get('id')) if isinstance(named, dict) else None
            if the_id is None or '/' not in the_id or plugin_host.BARE.fullmatch(named['id']):
                raise ValueError('id')
            if not _runs_in(named):         # first: what a later FreeVideo reads in it may be no plugin to this one
                raise Refused('other_version', package='FreeVideo')
            folder = plugin_host.folder_name(the_id)
            plugin_install._place(top, work / folder)          # read_manifest wants the folder named after the id
            ours = freevideos(url) and the_id.split('/')[0] == 'freevideo'
            manifest = plugin_host.read_manifest(work / folder, ours=ours)
        except (OSError, ValueError, KeyError, TypeError):
            raise Refused('not_a_plugin') from None
        if manifest['id'].split('/')[0].lower() != owner.lower() and not ours:
            raise Refused('owner_differs')
        here = plugin_host.folder_of(manifest['id'])
        if here is not None and here.parent == plugin_host.official_root():     # it comes with FreeVideo
            raise Refused('in_registry')
        stopped = plugin_install.stop_reason(manifest['id'])
        if stopped:
            raise Refused(stopped)
        try:
            listed = plugin_install.index([manifest['id']])
        except Refused:
            # The index says only which ids it has itself, and which it stopped. Read before, it must be read again for that.
            # Where it never was, neither is known, and an address needs it for nothing else: what it stops later is stopped then.
            if plugin_stop.said() is not None:
                raise Refused('no_index') from None
            listed = ()
        if manifest['id'] in listed:
            raise Refused('in_registry')
        plugin_install._fits(work / folder)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    return dict(owner=owner, repo=repo, commit=commit, at={**(dict(ref=ref) if ref else {}), **(dict(folder=inside) if inside else {})}, manifest=manifest, work=work, folder=folder)


def prepare(url, fetch=None):
    """What the confirm shows: {id, name, version, commit, at (where in the repository: install's), does (what it may do, by its author's
    word: plugin_install._may_do), login, avatar, icon_url, readme (plugin_faces, plugin_readme: shown before it is installed), installed (this id is already here), same (and it is this very commit), unchecked: True}, or a
    Refused reason (bad_address, fetch_failed, bad_archive, bad_files, no_commit, not_a_plugin, owner_differs, in_registry,
    paused, withdrawn, no_index, in_use, github_closed, other_version with its `package`)."""
    got = _checked(url, fetch)
    does, manifest = sorted(plugin_install._may_do(got['work'] / got['folder'])), got['manifest']
    from . import plugin_faces, plugin_icon, plugin_readme
    icon = plugin_icon.served(got['work'] / got['folder'], manifest['icon']) if manifest.get('icon') else None
    shutil.rmtree(got['work'], ignore_errors=True)
    place, who = plugin_readme.Repository(got['owner'], got['repo'], got['commit'], got['at'].get('folder', '')), plugin_faces.of_owner(got['owner'])
    shown = plugin_readme.remember(place, icon)
    here, source = (plugin_host.root() / got['folder']).exists(), (plugin_host.read_state().get(manifest['id']) or {}).get('source')
    same = here and isinstance(source, dict) and source.get('kind') == 'github' and source.get('commit') == got['commit']
    return dict(id=manifest['id'], name=manifest.get('name'), version=manifest.get('version'), commit=got['commit'], at=got['at'], does=does,
                installed=here, same=same, unchecked=True, **who, readme=shown + '/readme', icon_url=shown + '/icon' if icon else who.get('avatar'))


def _source(url, got):
    """What is kept of where it came from: newest() asks there again."""
    return dict(kind='github', url=url, commit=got['commit'], **got['at'])


def install(url, *, confirmed=False, replace=False, commit=None, at=None, fetch=None, busy=lambda: False):
    """Install; {installed: id, commit} (restart: true when it replaced one whose code cannot be let go before the next start) or
    {failed: reason}. `confirmed` is the person's yes to the confirm (and the extra line); `replace` their yes to replacing an
    installed one of the same id; `commit` and `at` the ones prepare showed (the confirm's text is then what is installed: 'changed' when
    the archive's commit is another)."""
    if confirmed is not True:
        return dict(failed='not_confirmed')
    try:
        got = _checked(url, fetch, pin=commit, at=at)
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
                with rows._now_from(manifest['id'], _source(url, got)):
                    if there:
                        older = rows._models_of(rows._manifest(rows.previous_folder(manifest['id'])))
                        rows._swap_in(manifest['id'], target, work / folder)
                    else:
                        plugin_install._place(work / folder, target)
                os.utime(target, (now, now))
            rows._let_go(manifest['id'], older)       # of the version before the one kept now
        rows._forget_found(manifest['id'])       # what its repository had was told of the version before: no update of this one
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


# ---------------------------------------------------------------- a newer one in its author's repository

def _get(address, most):
    """Up to `most` bytes of a small answer of GitHub's; Refused fetch_failed."""
    try:
        with _opener().open(urllib.request.Request(address, headers={'User-Agent': 'FreeVideo'}), timeout=LOOK_SECONDS) as answer:
            return answer.read(most)
    except urllib.error.HTTPError as error:
        plugin_install.note_pause(address, error)
        raise Refused('fetch_failed') from None
    except (OSError, ValueError):
        raise Refused('fetch_failed') from None


def _tip(refs, ref):
    """The commit a branch or tag is at (None: the default branch) in git's own list of a repository's refs; None where it has none.
    The list is lines that each begin with their length in four hex digits; a tag with a note of its own is followed by what it points to."""
    rows, at = {}, 0
    while at + 4 <= len(refs):
        try:
            size = int(refs[at:at + 4], 16)
        except ValueError:
            return None
        line = refs[at + 4:at + size].split(b'\0')[0].decode('utf-8', 'replace').split() if size > 4 else []
        if len(line) == 2 and re.fullmatch(r'[0-9a-f]{40}', line[0]):
            rows.setdefault(line[1], line[0])
        at += max(size, 4)
    return next((rows[name] for name in (('HEAD',) if ref is None else ('refs/heads/' + ref, 'refs/tags/%s^{}' % ref, 'refs/tags/' + ref)) if name in rows), None)


def _runs_in(manifest):
    """Whether this FreeVideo is one its author names (requires_freevideo). What cannot be read, or compared, keeps nobody from it."""
    wanted = manifest.get('requires_freevideo', manifest.get('requires-freevideo'))
    try:
        return not plugin_registry.parse_range(wanted) or plugin_registry.in_range(plugin_registry.current_product_version(), wanted)
    except (OSError, ValueError):       # FreeVideo's own version is not known
        return True


def newest(source, get=None):
    """{commit, version (None: not known)} that the repository of a record (_source) has now. Two small requests to GitHub and none
    to anybody else; the second only where something was sent there since. Refused when it cannot be told."""
    get = get or _get
    owner, repo, path = parse(source.get('url'))
    ref, folder = _place_of(source)
    commit = _tip(get('https://github.com/%s/%s.git/info/refs?service=git-upload-pack' % (owner, repo), MOST_REFS), ref or path)
    if commit is None:
        raise Refused('fetch_failed')
    if commit == source.get('commit'):
        return dict(commit=commit, version=None)
    try:
        address = 'https://raw.githubusercontent.com/%s/%s/%s/%splugin.json' % (owner, repo, commit, urllib.parse.quote(folder + '/') if folder else '')
        value = json.loads(get(address, MOST_MANIFEST))
        if isinstance(value, dict) and not _runs_in(value):       # for a later FreeVideo: not offered here
            return dict(commit=source.get('commit'), version=None)
        version = value.get('version') if isinstance(value, dict) else None
    except (Refused, ValueError, RecursionError):
        version = None
    return dict(commit=commit, version=version.strip()[:40] if isinstance(version, str) and version.strip() else None)


def update(plugin_id, folder, current, source, *, allowed=frozenset(), busy=lambda: False, fetch=None, get=None):
    """What its author's repository has now in place of the installed version, which is kept as the one before: the answer of
    plugin_row_actions.update. The caller holds the plugin's lock."""
    from . import plugin_needs_here, plugin_row_actions as rows
    try:
        found = newest(source, get)
        if found['commit'] == source.get('commit'):
            return dict(ok=True, latest=True, version=current['version'] if current else None)
        got = _checked(source['url'], fetch, pin=found['commit'], at=source)
    except Refused as refused:
        raise rows.Failed('paused' if refused.reason == 'github_closed' else refused.reason if refused.reason in (*rows.LASTING, 'no_space')
                          else 'download_failed' if refused.reason in ('fetch_failed', 'no_index') else 'verify_failed', **refused.more) from None
    except (OSError, ValueError) as error:
        raise rows.Failed('no_space' if plugin_install._disk(error) == 'no_space' else 'verify_failed') from None
    manifest, work = got['manifest'], got['work']
    try:
        if manifest['id'] != plugin_id:
            raise rows.Failed('verify_failed')
        more = sorted((plugin_host._asks(work / got['folder']) or set()) - (plugin_host._asks(folder) or set()))
        if not allowed.issuperset(more):
            return dict(ok=False, error='asks_more', version=manifest['version'], asks=more)
        lost = plugin_needs_here.missing(manifest.get('needs') or {})
        if lost:
            return dict(ok=False, error='needs', version=manifest['version'], needs=lost)
        was_running = rows._runs(plugin_id)
        with plugin_host.held():
            if (plugin_host.read_state().get(plugin_id) or {}).get('source') != source:
                raise rows.Failed('busy')       # another program changed it meanwhile: looked at afresh
            older = rows._models_of(rows._manifest(rows.previous_folder(plugin_id)))
            with rows._now_from(plugin_id, _source(source['url'], got)):
                rows._swap_in(plugin_id, folder, work / got['folder'])
        rows._let_go(plugin_id, older)
    except OSError as error:
        raise rows.Failed('no_space' if plugin_install._disk(error) == 'no_space' else 'verify_failed') from None
    finally:
        shutil.rmtree(work, ignore_errors=True)
    now = time.time()
    os.utime(plugin_host.folder_of(plugin_id), (now, now))
    rows._keep_left(plugin_id, None)
    return dict(ok=True, version=manifest['version'], previous_version=rows.previous_version(plugin_id), **rows._after(plugin_id, manifest, was_running, busy))
