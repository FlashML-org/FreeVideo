"""Publishing a plugin without giving FreeVideo access to GitHub ("Upload it yourself").

The person sees the same preview as with a sign-in. Then FreeVideo lays out exactly those files in a folder, the person puts
them into a public repository of their own in the browser, and tells FreeVideo its address. FreeVideo reads that repository as
anyone can, compares every file with the folder, and gives the page where the request is sent.

- start(id, digest, confirmed)  {folder, files, create | upload}   the folder's name and the GitHub page to open
- show(id)                      opens the folder on this computer
- address(id, text)             {id, login, issue}                 issue: the page with the request filled in; None for an update,
                                                                   which the registry finds by itself
- sent(id)                      {sent, review_url?}                whether the request is there

Nothing here has a token. GitHub answers 60 such questions an hour, so sent() is for the page to ask when the person comes back
to it, not all the time. Problem codes besides plugin_publishing's: bad_address, no_repository, organization, files_differ (with the names).
"""
import hashlib
import json
import re
import shutil
import threading
import time
import urllib.parse
from pathlib import Path

from . import plugin_git, plugin_publish_page, plugin_publishing
from .plugin_publishing import GITHUB, REPOSITORY_NAME, GitHub, Problem

ADDRESS = re.compile(r'(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/([A-Za-z0-9_][A-Za-z0-9._-]{0,99})(?:/(?:tree|blob)/([^?#]+)|[/?#].*)?(?:[?#].*)?')
MOST_NAMES = 5
# Files a system or git itself puts into a repository, which a person dragging a folder does not see. Only these: the registry takes the
# commit's whole folder, so any other hidden file would be installed with the plugin without anyone having looked at it. Nothing of a
# plugin reads these; a .gitattributes that changes what GitHub hands out is refused by the registry (archive_differs).
UNSEEN = ('.DS_Store', '.gitignore', '.gitattributes')
RESERVED = re.compile(r'(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\..*)?', re.I)     # names Windows keeps for itself
_lock = threading.Lock()
_begun = {}         # plugin id -> dict(folder, files {path: git's id of its bytes}, digest)


def _blob(data):
    return hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest()


def _folder_name(shown, plugin_id):
    """The plugin's name as a folder's name, on every system."""
    name = re.sub(r'\s+', ' ', re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', ' ', shown or '')).strip(' .')[:60].strip(' .')
    return plugin_id.split('/')[1] if not name or RESERVED.fullmatch(name) else name


def laid_out(work):
    """{path: git's id of its bytes} of what a person can put into a repository in the browser."""
    return {path: _blob(data) for path, data in work['files'].items() if not any(part.startswith('.') for part in path.split('/'))}


def _inside(rest, branch):
    """The folder an address names after /tree/ or /blob/: '' for the whole repository. Only the main branch is ever published."""
    rest = urllib.parse.unquote(rest or '').strip('/').removesuffix('plugin.json').rstrip('/')
    if rest in ('', branch):
        return ''
    folder = rest.removeprefix(branch + '/')
    if folder == rest or len(folder) > 200 or not plugin_publishing.registry.FOLDER_RE.fullmatch(folder):
        raise Problem('bad_address', 'This is not the address of a plugin on GitHub.')
    return folder


def differences(hub, login, name, commit, inside, files, written=()):
    """The first names that are not the same in `files` ({path: git's id}) and in that folder of the commit; one inside a large repository
    is reached folder by folder, as the whole tree does not fit in one answer. written: files FreeVideo adds itself when the author has
    none (LICENSE, README.md); the ones there may say it in other words. UNSEEN ones there do not count, but a link of such a name does."""
    def tree(of, more=''):
        return (hub.call('GET', '/repos/%s/%s/git/trees/%s%s' % (login, name, of, more), expect=(200, 404))[1] or {}).get('tree') or []
    root = commit
    for part in inside.split('/') if inside else ():
        root = root and next((row.get('sha') for row in tree(root) if row.get('path') == part and row.get('type') == 'tree'), None)
    there = {row.get('path'): row.get('sha') for row in (tree(root, '?recursive=1') if root else ()) if row.get('type') != 'tree'
             and not (str(row.get('path')).split('/')[-1] in UNSEEN and row.get('mode') in ('100644', '100755'))}
    return sorted(path for path in {*there, *files} if there.get(path) != files.get(path) and not (path in written and path in there))[:MOST_NAMES]


def _files(plugin_id, preview, work):
    """What goes into the folder. A name that starts with a dot is left out: file managers hide it, so it would not be dragged
    along. The LICENSE and README FreeVideo writes itself name no account: there is none yet."""
    files = {path: data for path, data in work['files'].items() if not any(part.startswith('.') for part in path.split('/'))}
    if plugin_id.startswith('local/'):
        if 'LICENSE' in work['written']:
            files['LICENSE'] = plugin_publishing.MIT.format(year=time.gmtime().tm_year, author='the author of ' + preview['name']).encode()
        if 'README.md' in work['written']:
            files['README.md'] = ('# %s\n\n%s\n\nA FreeVideo plugin.\n' % (preview['name'], preview['sentence'] or '')).encode()
    return files


def start(publisher, plugin_id, digest, confirmed):
    preview, work = plugin_publish_page.seen(plugin_id, digest, confirmed)
    files, record = _files(plugin_id, preview, work), plugin_publishing.read_record(work['folder'])
    name = _folder_name(preview['name'], plugin_id)
    with _lock:
        base = publisher.state / 'by-hand' / hashlib.sha256(plugin_id.encode()).hexdigest()[:16]
        shutil.rmtree(base, ignore_errors=True)
        for number in range(2, 100):
            if not base.exists():
                break
            base = base.with_name('%s-%d' % (base.name.partition('-')[0], number))      # another program has a file of the last one open
            shutil.rmtree(base, ignore_errors=True)
        folder = base / name
        for path, data in files.items():
            target = folder / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        _begun[plugin_id] = dict(folder=folder, files={path: _blob(data) for path, data in files.items()}, digest=digest)
    out = dict(folder=name, files=len(files))
    if preview['update'] and record.get('repository'):
        at = urllib.parse.quote(record.get('branch') or 'main') + ('/' + record['folder'] if record.get('folder') else '')
        return dict(out, upload='%s/%s/upload/%s' % (GITHUB, record['repository'], at),
                    repository='%s/%s%s' % (GITHUB, record['repository'], '/tree/' + at if record.get('folder') else ''))
    return dict(out, create='%s/new?%s' % (GITHUB, urllib.parse.urlencode(dict(
        name=REPOSITORY_NAME + plugin_id.split('/')[1], description=(preview['sentence'] or '')[:350], visibility='public'))))


def _of(plugin_id):
    with _lock:
        found = _begun.get(plugin_id)
    if found is None or not found['folder'].is_dir():
        raise Problem('changed', 'FreeVideo was closed since; look at the plugin again.')
    return found


def show(publisher, plugin_id):
    import subprocess
    import sys
    folder = _of(plugin_id)['folder']
    if sys.platform == 'darwin':
        try:
            subprocess.Popen(['open', str(folder)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return dict(ok=True, path=str(folder))
        except OSError:
            return dict(ok=False, path=str(folder))
    from .comfy_library import show_folder
    return dict(ok=bool(show_folder(folder)), path=str(folder))


def address(publisher, plugin_id, text):
    """Looks at the repository the person made, as anyone sees it."""
    begun = _of(plugin_id)
    where = ADDRESS.fullmatch(text.strip()) if isinstance(text, str) and len(text) < 500 else None
    if not where:
        raise Problem('bad_address', 'This is not the address of a repository on GitHub.')
    hub, name = GitHub(None, publisher.request), where.group(2).removesuffix('.git')
    found = hub.repository(where.group(1).lower(), name)
    owner = (found or {}).get('owner') or {}
    if found is None or found.get('private') or not isinstance(owner.get('id'), int):
        raise Problem('no_repository', 'There is no public repository at this address.')
    if owner.get('type') != 'User':       # the registry takes a request from the repository's owner only, and an organization sends none
        raise Problem('organization', 'The repository belongs to an organization; it has to be in the person\'s own account.')
    login, name, branch = str(owner['login']).lower(), found.get('name') or name, found.get('default_branch') or 'main'
    account = dict(id=owner['id'], login=login)
    if not plugin_id.startswith('local/') and plugin_id.split('/')[0] != login:
        raise Problem('not_owner', 'This plugin belongs to another GitHub account.')
    commit = hub.head(login, name, branch)
    inside = _inside(where.group(3), branch)
    differ = differences(hub, login, name, commit, inside, begun['files'])
    if differ:
        raise Problem('files_differ', 'The files on GitHub are not the ones in the folder.', files=differ)
    old = publisher.folder(plugin_id, login)
    if plugin_publishing.read_record(old).get('owner') not in (None, account['id']):
        raise Problem('not_owner', 'This plugin was published from another GitHub account.')
    new_id = '%s/%s' % (login, plugin_id.split('/')[1])
    entry = publisher.entry_if_read(new_id)
    if entry is not None and account['id'] not in plugin_publishing.registry.owner_ids(entry):
        raise Problem('name_published_by_other', 'A plugin with this name is already published by someone else; rename it first.')
    preview, work = publisher.prepare(plugin_id)
    if preview['digest'] != begun['digest']:
        raise Problem('changed', 'The plugin changed since you looked at it.')
    new_id = plugin_publish_page.adopt(publisher, plugin_id, account)
    with _lock:
        _begun[new_id] = _begun.pop(plugin_id)
    folder = publisher.folder(new_id, login)
    with publisher.lock:
        record = plugin_publishing.read_record(folder)
        tree = plugin_git.git(folder, 'rev-parse', plugin_git.PRIVATE + '^{tree}').strip()
        record = dict(record, repository='%s/%s' % (login, name), branch=branch, commit=commit, sent_tree=tree, pictures=plugin_publishing.pictures_sent(work))
        for stale in ('begun', 'folder'):
            record.pop(stale, None)
        if inside:
            record['folder'] = inside
        ask = publisher.must_ask(entry, record)
        if ask:
            record['asking'] = commit           # submitted once the request is there (sent)
            plugin_publishing.write_record(folder, record)
        else:
            publisher.submitted(folder, record, work['fields']['version'], account, tree)
    if not ask:
        return dict(id=new_id, login=login, issue=None)
    title, body = publisher.request_text(new_id, record)
    return dict(id=new_id, login=login, issue='%s/%s/issues/new?%s' % (GITHUB, plugin_publishing.registry_repo(), urllib.parse.urlencode(dict(title=title, body=body))))


def sent(publisher, plugin_id):
    """Whether the request the person sends in the browser is there; when it is, the plugin counts as submitted."""
    login = plugin_id.split('/')[0]
    folder = publisher.folder(plugin_id, login)
    record = plugin_publishing.read_record(folder)
    commit = record.get('asking')
    if not commit:
        return dict(sent=bool(record.get('version')), review_url=(record.get('request') or {}).get('url'))
    try:
        rows = GitHub(None, publisher.request).call('GET', '/repos/%s/issues?creator=%s&state=all&per_page=20' % (plugin_publishing.registry_repo(), login))[1]
    except Problem:             # not reached, or asked too often: not known yet
        return dict(sent=False)
    row = next((r for r in rows or [] if isinstance(r, dict) and commit in str(r.get('body'))), None)
    if row is None:
        return dict(sent=False)
    with publisher.lock:
        record = plugin_publishing.read_record(folder)
        if record.pop('asking', None) == commit:
            record['request'] = dict(number=row.get('number'), url=row.get('html_url'))
            version = json.loads((Path(folder) / 'plugin.json').read_text(encoding='utf-8')).get('version')
            publisher.submitted(folder, record, version, dict(id=(row.get('user') or {}).get('id')), record['sent_tree'])
    with _lock:
        _begun.pop(plugin_id, None)
    return dict(sent=True, review_url=row.get('html_url'))
