"""Publishing from the page (internal: the make sheet's closing step and the own plugin's Publish key
share ONE confirm screen). The AI's tools
(agent/plugin_publish_tools) stay as they are; these routes are for the page. Every one is this computer with the page's
header. Nothing is uploaded until /confirm, which takes the digest the person saw and refuses (409 changed) when the
plugin no longer matches it: the approval is of exact content.

- GET  /freevideo/plugins/publishing                    {available, signed_in, login, theirs, tool: whether GitHub's tool is here}
- POST /freevideo/plugins/publishing/login              {user_code, verification_uri, expires_in}; the waiting runs here.
                                                        {theirs: true} instead, after the person said yes to it: {login}
- GET  /freevideo/plugins/publishing/login              {step: tool|code|done|expired|declined|failed|none, ...}, at once
                                                       (tool: GitHub's own tool is being downloaded, {got, size})
- POST /freevideo/plugins/publishing/login/cancel       {ok}
- POST /freevideo/plugins/<o>/<n>/publish/prepare       {update?, only?, repository?} (only: to GitHub and not to the list, as `repository` when a
                                                        name is given: repository_taken, bad_repository_name) -> {digest, update, version, card, licence, checked, files, left_out, media: [{n, file, kind, width,
                                                        height}]}; needs no
                                                        sign-in: `author` and `repository` are null then
- GET  /freevideo/plugins/<o>/<n>/publish/media?digest=&n=     one of `media`, as it goes up
- POST /freevideo/plugins/<o>/<n>/publish/confirm       {digest, confirmed: true, only?, repository?} -> 202 {job}; needs_login keeps what was
                                                        seen, so the same digest is confirmed again after signing in
- POST /freevideo/plugins/publishing/logout             {ok, revoke_uri}: the token is deleted here; the link is where to take the access away
- POST /freevideo/plugins/<o>/<n>/publish/by_hand[/open|/address|/sent]   without a sign-in: plugin_by_hand
- GET  /freevideo/plugins/<o>/<n>/publish/status        what the registry says about it (Publisher.status)
- GET  /freevideo/plugins/publishing/jobs/<job>         {state: running|done|failed, id, error?, share_url?, review_url?, repository?}
                                                        (only: no share_url, and `repository` is the address to open)
Failures: {error: <code>} (plugin_publishing.Problem codes, plus changed, not_confirmed, no_job). The sign-in ends with the publishing it
was for, whatever came of it. `theirs` is the account of a gh the person signed in themselves, or null.
"""
import re
import secrets
import threading
import time

from . import plugin_privacy, plugin_publishing, plugin_registry

STEP_SECONDS = 10
_lock = threading.Lock()
_login = dict(step='none')
_cancel = threading.Event()
_jobs = {}
_pending = {}      # plugin id -> (digest, preview, work, made_at)
_refused = {}      # plugin id -> (digest, the commit made elsewhere the person was shown for it)
PENDING_SECONDS = 1800
MOST_JOBS = 20


def _code(problem):
    return getattr(problem, 'code', 'failed')


def state(publisher):
    out = dict(available=True, signed_in=False, login=None, theirs=None)
    try:
        token, account = publisher.account()
        out.update(signed_in=bool(account), login=account['login'] if account else None)
    except plugin_publishing.Problem:
        pass
    if not out['signed_in']:
        out.update(theirs=publisher.theirs(), tool=publisher.sign_in.ready())
    return out


def use_theirs(publisher):
    login_cancel(publisher)
    return dict(login=publisher.use_theirs()['login'])


def login_start(publisher):
    """The code to type at GitHub; a thread waits for the person and keeps the result."""
    global _cancel
    _cancel.set()
    _set(step='tool')           # GitHub's tool comes first when it is not here yet
    try:
        card = publisher.login_start()
    except plugin_publishing.Problem:
        _set(step='failed')
        raise
    _cancel = mine = threading.Event()       # each sign-in its own: a cancelled one says nothing any more
    with _lock:
        _login.clear()
        _login.update(step='code', user_code=card['user_code'], verification_uri=card['verification_uri'])
    threading.Thread(target=_wait, args=(publisher, mine), daemon=True).start()
    return dict(user_code=card['user_code'], verification_uri=card['verification_uri'], expires_in=card['expires_in'])


def _set(**values):
    with _lock:
        _login.clear()
        _login.update(values)


def _wait(publisher, cancelled):
    def ended(**values):
        if not cancelled.is_set():
            _set(**values)
    try:
        while not cancelled.is_set():
            got = publisher.login_wait(STEP_SECONDS)
            if got.get('state') == 'waiting':
                if got.get('user_code'):     # a renewed code
                    with _lock:
                        _login.update(user_code=got['user_code'])
                continue
            if got.get('state') == 'signed_in':
                return ended(step='done', login=got['login'])
            return ended(step=got['state'] if got.get('state') in ('expired', 'declined') else 'failed')
    except plugin_publishing.Problem:
        ended(step='failed')
    except Exception:   # noqa: BLE001 - the page only needs to know it stopped
        ended(step='failed')


def login_state(publisher=None):
    with _lock:
        now = dict(_login)
    if now['step'] == 'tool' and publisher is not None:
        now.update(publisher.sign_in.getting() or {})
    return now


def login_cancel(publisher):
    _cancel.set()
    publisher.login_cancel()
    _set(step='none')
    return dict(ok=True)


def _versions(step):
    """step(), or None when git is not here or its store cannot be used: preparing says so then."""
    try:
        return step()
    except (RuntimeError, OSError):     # plugin_git's own are RuntimeErrors
        return None


def adopt(publisher, plugin_id, account=None):
    """A plugin made before sign-in has the owner `local` (<local>/<name>); one the AI made under another owner's name
    (copied from the plugin it started from) and never published is the same case: it becomes the signed-in account's
    own, the folder, plugin.json, the switch's record and the plugin's versions moving with it. One installed (from the
    registry, a repository or a folder without the maker's mark), or whose id is another person's in the plugin list, is
    never renamed. `account`: whose it becomes when nobody is signed in (uploaded by hand). Returns the id to publish."""
    import os
    from . import plugin_catalog, plugin_dev, plugin_git, plugin_host, plugin_row_actions
    owner, _, name = plugin_id.partition('/')
    entry = plugin_host.read_state().get(plugin_id)
    came = isinstance(entry, dict) and entry.get('source')
    if owner == 'local':
        if came:   # installed from the registry or a repository: never someone else's made mine
            raise plugin_publishing.Problem('not_mine', 'This plugin was installed, not made here.')
        account = account or publisher.account()[1]
        if not account:
            raise plugin_publishing.Problem('needs_login', 'Sign in to GitHub first.')
    else:
        folder = plugin_host.root() / plugin_host.folder_name(plugin_id)
        if came or owner == plugin_host.OFFICIAL_OWNER or not plugin_dev.made_here(folder) \
                or plugin_publishing.read_record(folder).get('version') or plugin_id in plugin_catalog.ids():
            return plugin_id
        try:
            account = account or publisher.account()[1]
        except plugin_publishing.Problem:
            return plugin_id
        if not account or owner.lower() == str(account['login']).lower():
            return plugin_id
    new_id = '%s/%s' % (account['login'], name)
    old = plugin_host.root() / plugin_host.folder_name(plugin_id)
    target = plugin_host.root() / plugin_host.folder_name(new_id)
    if not old.is_dir():
        raise plugin_publishing.Problem('no_plugin', 'There is no plugin with that name here.')
    if target.exists():
        raise plugin_publishing.Problem('name_taken', 'You already have a plugin with that name.')
    if plugin_publishing.read_record(target).get('version'):     # published from here, then uninstalled: its versions are still kept
        raise plugin_publishing.Problem('name_taken', 'You already published a plugin with that name.')
    with publisher.lock:
        # What the person changed since is a version of its own; the new id is not: it goes into the newest one below.
        kept = _versions(lambda: plugin_git.is_repository(old) and (plugin_git.save_version(old, 'Changes before publishing'), True)[1])
        old_git = plugin_git.git_dir(old)
        with plugin_host.held():        # the folder, its record and its earlier name in one step, for any other program here
            os.replace(old, target)     # refused while a file of it is open (Windows): then nothing has changed
            try:
                plugin_row_actions.write_id(target, new_id)
            except BaseException:
                os.replace(target, old)
                raise
            if old_git.exists():
                new_git = plugin_git.git_dir(target)
                if new_git.exists():        # the versions of one that was never published and is uninstalled: kept, out of the way
                    os.replace(new_git, new_git.with_name('%s-%s.old' % (new_git.name, secrets.token_hex(4))))
                os.replace(old_git, new_git)
            with plugin_host.changing() as state:
                if plugin_id in state:
                    state[new_id] = state.pop(plugin_id)
            plugin_host.add_alias(plugin_id, new_id)
        if kept:
            _versions(lambda: plugin_git.amend(target))
        plugin_host.forget_loaded(plugin_id)
    try:
        plugin_host.reload(new_id)
    except Exception:   # noqa: BLE001 - it is read again at the next start
        pass
    return new_id


def _languages(plugin_id, card, files):
    """What goes up of the plugin's words in every language, [{tag, language (its own name), name, said, usage}], its own
    first, read from the plugin.json that goes up; a language it does not write something in has none of it."""
    import json
    from . import i18n, plugin_host
    try:
        said = json.loads(files['plugin.json']).get('i18n')
    except (KeyError, ValueError, AttributeError):
        said = None
    words = plugin_host._i18n(said, plugin_id)
    names = {tag: row['name'] for tag, row in {**i18n.available_languages(drafts=True), **i18n.BUILT_IN}.items()}
    # The manifest does not say which language its own words are in: English, as asked for, or the maker's Chinese.
    text = '%s %s' % (card['name'], card['said'] or '')
    own = 'zh-Hans' if re.search('[\u3400-\u9fff]', text) and not re.search('[\u3040-\u30ff]', text) else 'en'
    rows = [dict(tag=own, name=card['name'], said=card['said'], usage=(card['usage'] or {}).get('text'))]
    rows += [dict(tag=tag, name=row.get('name'), said=row.get('description'), usage=row.get('usage'))
             for tag, row in words.items() if tag != own]
    return [dict(row, language=names.get(row['tag'], row['tag'])) for row in rows]


def _source(fields, author):
    """What it was made from, for the card: another plugin ({id, name, author}), another project ({repository, name, author, porter})."""
    from . import plugin_catalog, plugin_registry
    based, port = (fields['based_on'] or (None,))[0], fields['ported_from']
    known = isinstance(based, str) and plugin_registry.ID.fullmatch(based)
    return dict(based_on=plugin_catalog.made_from(based) if known else None,
                ported_from=plugin_catalog.ported(port[0], fields['porter'] or author) if port else None)


MADE_BY_THE_SYSTEM = re.compile(r'^\.fv-plugin-dev$|(^|/)(\.DS_Store$|\.git/|\.idea/|\.vscode/|__pycache__/)|\.py[co]$')


def _left_out(preview):
    """The plugin's files that stay here, for the person to see; not what a system, an editor or FreeVideo itself puts into every folder."""
    return [name for name in preview.get('left_out') or [] if not MADE_BY_THE_SYSTEM.search(name)]


def _media(preview, work):
    """The pictures and videos that go up, for the person to look at: what they show nobody else can check. Of an update those that
    did not go up the last time. `n`: which one to ask picture() for."""
    before = set(work['before']) if preview['update'] else ()
    return [dict(n=n, file=one['file'], kind=one['type'].split('/')[0], width=one['width'], height=one['height'])
            for n, one in enumerate(work['pictures']) if one['sha256'] not in before]


def picture(plugin_id, digest, n):
    """(type, bytes) of one of _media's: exactly what goes up, not the file in the plugin's folder."""
    with _lock:
        found = _pending.get(plugin_id)
    if found is None or not isinstance(digest, str) or found[0] != digest or time.time() - found[3] > PENDING_SECONDS:
        raise plugin_publishing.Problem('changed', 'The plugin changed since you looked at it.')
    all_ = found[2]['pictures']
    if not (isinstance(n, str) and n.isascii() and n.isdecimal() and len(n) < 6 and int(n) < len(all_)):
        raise plugin_publishing.Problem('no_picture', 'There is no such picture.')
    return all_[int(n)]['type'], all_[int(n)]['data']


def prepare(publisher, plugin_id, update=False, only=False, repository=None):
    if publisher.token():       # signed out: it is looked at under its present id, and moves when it is confirmed
        plugin_id = adopt(publisher, plugin_id)
    from . import plugin_usage
    preview, work = publisher.prepare(plugin_id, update=bool(update), **_only(only, repository))
    with _lock:
        _pending[plugin_id] = (preview['digest'], preview, work, time.time())
    card = dict(name=preview['name'], author=preview['author'], said=preview['sentence'], icon=bool(preview.get('icon')),
                usage=plugin_usage.shown(plugin_id, work['folder'], work['fields']['usage'] and {'pictures': [], **work['fields']['usage']}))
    return dict(digest=preview['digest'], update=preview['update'], version=preview['version'],
                card=dict(card, languages=_languages(plugin_id, card, work['files'])),
                licence=preview['licence'], repository=preview['repository'], checked=True, removed=preview.get('removed'), left_out=_left_out(preview), media=_media(preview, work),
                files=[row['path'] for row in preview['files']], fonts=preview.get('fonts'), **({'content': preview['content']} if only else {}), **_source(work['fields'], preview['author']), id=plugin_id)   # id: the new one when it was adopted


def seen(plugin_id, digest, confirmed):
    """(preview, work) the person said yes to; each is good for one yes."""
    if confirmed is not True or not isinstance(digest, str):
        raise plugin_publishing.Problem('not_confirmed', 'Nothing is published without your yes.')
    with _lock:
        found = _pending.pop(plugin_id, None)
    if found is None or found[0] != digest or time.time() - found[3] > PENDING_SECONDS:
        raise plugin_publishing.Problem('changed', 'The plugin changed since you looked at it.')
    return found[1], found[2]


def _only(only, repository):
    return dict(only=True, repository=repository or None) if only is True else {}


def confirm(publisher, plugin_id, digest, confirmed, update=False, over=None, notes=None, only=False, repository=None):
    """The job id; Problem not_confirmed without the person's yes, changed when what would go up is not what they saw. `over`:
    the commit made elsewhere they chose to publish on top of, as the refused job named it. `notes`: what an update changes, in
    the person's own words, public with it. `only`, `repository`: as they were looked at with (the digest says which)."""
    if confirmed is not True or not isinstance(digest, str):
        raise plugin_publishing.Problem('not_confirmed', 'Nothing is published without your yes.')
    if not publisher.token():
        raise plugin_publishing.Problem('needs_login', 'Sign in to GitHub first.')
    seen(plugin_id, digest, confirmed)
    plugin_id = adopt(publisher, plugin_id)
    job = secrets.token_hex(8)
    with _lock:
        if _refused.pop(plugin_id, None) != (digest, over):      # good for this copy and for the commit the person was shown
            over = None
        for old in list(_jobs)[:max(0, len(_jobs) - MOST_JOBS)]:
            _jobs.pop(old, None)
        _jobs[job] = dict(state='running', id=plugin_id)

    def run():
        where = None
        try:
            with publisher.lock:
                # Prepared again: the files are read afresh, and must be exactly the ones the person approved. The sign-in stays
                # for the next one until its 15 minutes are over; every one of them is looked at and approved.
                preview, work = publisher.prepare(plugin_id, update=bool(update), **_only(only, repository))
                if preview['digest'] != digest:
                    raise plugin_publishing.Problem('changed', 'The plugin changed since you looked at it.')
                if update and isinstance(notes, str):
                    here = plugin_privacy.not_public(plugin_privacy.this_computer(), [plugin_id])      # as public as the files, so cleaned as they are
                    work['notes'] = plugin_privacy.clean_text(notes[:plugin_registry.MOST_NOTES], users=here, computers=here, works=tuple(publisher.works() or ()), bare=True)[0]
                where = preview['repository']
                done = publisher._upload(plugin_id, preview, work, over)
            _jobs[job] = dict(state='done', id=plugin_id, repository=where) if only is True else dict(state='done', id=plugin_id, share_url=done.get('share_link'), version=done.get('published'),
                              review=done.get('review'), review_url=done.get('review_url'))
        except plugin_publishing.Problem as problem:
            found = {key: problem.details[key] for key in ('over', 'since') if problem.details.get(key)}
            with _lock:
                if 'over' in found:
                    _refused[plugin_id] = (digest, found['over'])
                _jobs[job] = dict(state='failed', id=plugin_id, error=_code(problem), repository=where, **found)
        except Exception:   # noqa: BLE001
            _jobs[job] = dict(state='failed', id=plugin_id, error='failed')
    threading.Thread(target=run, daemon=True).start()
    return job


def job_state(job):
    with _lock:
        return dict(_jobs[job]) if job in _jobs else None


REVOKE_URI = 'https://github.com/settings/applications'


def logout(publisher):
    login_cancel(publisher)
    publisher.sign_out()
    return dict(ok=True, revoke_uri=REVOKE_URI)
