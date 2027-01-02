"""The creator side of the plugin page: the plugins the
person made, their saved versions, and going back to one. Publishing and sharing are the publisher's (plugin_publishing,
the /plugins/<owner>/<name>/publish, update and /plugins/publishing routes); this only answers what the list and the
detail show from this computer, nothing from the network.

- mine(): the installed plugins the person made: not FreeVideo's own and not one installed from the registry or a
  GitHub address (those record where they came from). Each: id, name, version, icon, state ('local' never published,
  'published' as published, 'changed' changed since it was published), published (the version), withdrawn, versions (how
  many are saved).
- versions(id): [{n, saved, message, current}] newest first; n counts from 1 at the first version.
- restore(id, n): the folder gets the files of version n as a NEW version; every earlier version stays, so a restore
  is never a loss and can itself be restored from. Unsaved changes are saved first. The running plugin is read again.
"""
import threading
import time

from . import plugin_git, plugin_host, plugin_publishing


class Failed(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _came_from(plugin_id):
    entry = plugin_host.read_state().get(plugin_id)
    source = entry.get('source') if isinstance(entry, dict) else None
    return source.get('kind') if isinstance(source, dict) else None


def _own_folder(plugin_id):
    """The folder of a plugin the person made here; Failed 'no_plugin' for anything else (official, installed)."""
    plugin_id = plugin_host.plugin_id(plugin_id) if isinstance(plugin_id, str) else None
    folder = plugin_host.folder_of(plugin_id) if plugin_id else None
    if folder is None or not folder.is_dir() or folder.parent.resolve() != plugin_host.root().resolve() or plugin_id.startswith(plugin_host.OFFICIAL_OWNER + '/'):
        raise Failed('no_plugin')
    if _came_from(plugin_id):
        raise Failed('not_mine')
    return plugin_id, folder


def _repository(folder):
    try:
        plugin_git.ensure_repository(folder)
    except (RuntimeError, plugin_git.GitMissing, OSError, plugin_git.UnsafeRepository):
        raise Failed('no_versions') from None


def _opens(record):
    """For one that passed: open_from (others find it in the list from then) or waits_until (people who have it get the update from
    then), as the registry said last, while that is still to come."""
    said = record.get('said') if isinstance(record.get('said'), dict) else {}
    answer = said.get('answer') if said.get('commit') == record.get('commit') and isinstance(said.get('answer'), dict) else {}
    now = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    return {key: answer[key] for key in ('open_from', 'waits_until') if isinstance(answer.get(key), str) and now < answer[key]}


def _changed(folder, sent):
    """Whether the plugin's folder holds something else than the version whose tree is `sent`. Only looked at, never saved here: the
    list is read while a publish works in the same repository."""
    tree = plugin_git.git(folder, 'rev-parse', plugin_git.PRIVATE + '^{tree}', check=False).strip()
    return bool(plugin_git.git(folder, '--no-optional-locks', 'status', '--porcelain', '--ignore-submodules=dirty', check=False).strip() or tree and tree != sent)


def _row(plugin_id, folder, manifest):
    row = dict(id=plugin_id, name=manifest['name'], version=manifest['version'], icon=bool(manifest.get('icon')),
               state='local', published=None, withdrawn=False, review=False, listed=False, closed=False, versions=0)
    try:
        if plugin_git.is_repository(folder):
            record = plugin_publishing.read_record(folder)
            row['versions'] = len(plugin_git.versions(folder))
            if record.get('kept') and record.get('repository'):
                row['repository'] = '%s/%s' % (plugin_publishing.GITHUB, record['repository'])     # on GitHub, and not sent to the list
                if not record.get('version') and _changed(folder, record['kept']):
                    row['behind'] = True        # what is there is older than what is here
            if record.get('version'):
                version = record['version']
                listed, closed = record.get('listed_version') == version, record.get('closed_version') == version
                url = (record.get('request') or {}).get('url')
                if isinstance(url, str) and url:
                    row['review_url'] = url        # the registry's review page, as status gives it
                if isinstance(record.get('published_at'), str):
                    row['sent_at'] = record['published_at']
                row.update(published=version, withdrawn=bool(record.get('withdrawn')), listed=listed, closed=closed,
                           review=bool(record.get('commit')) and not listed and not closed, **(_opens(record) if listed else {}))
                row['state'] = 'changed' if _changed(folder, record.get('private_tree')) else 'published'
    except (RuntimeError, plugin_git.GitMissing, OSError, plugin_git.UnsafeRepository):
        pass
    return row


def mine():
    rows = []
    base = plugin_host.root()
    try:
        folders = sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith('.') and not p.name.endswith('.old'))
    except OSError:
        return rows
    for folder in folders:
        plugin_id = plugin_host.id_of_folder(folder.name)
        if plugin_id is None or plugin_id.startswith(plugin_host.OFFICIAL_OWNER + '/') or _came_from(plugin_id):
            continue
        try:
            manifest = plugin_host.read_manifest(folder)
        except (ValueError, OSError):
            continue
        rows.append(_row(plugin_id, folder, manifest))
    return rows


def versions(plugin_id):
    plugin_id, folder = _own_folder(plugin_id)
    _repository(folder)
    shas = plugin_git.versions(folder)
    head = plugin_git.head(folder)
    record = plugin_publishing.read_record(folder)
    # what is on sale: the submitted version once the registry lists it (before that it is only waiting)
    on_sale = record.get('private_tree') if record.get('listed_version') == record.get('version') else None
    rows = []
    marked = False
    for index, (sha, message) in enumerate(shas):
        number = len(shas) - index
        saved = plugin_git.git(folder, 'log', '-1', '--format=%ct', sha, check=False).strip()
        body = plugin_git.git(folder, 'log', '-1', '--format=%B', sha, check=False)
        taken = next((l[len(plugin_git.RESTORES):].strip() for l in body.splitlines() if l.startswith(plugin_git.RESTORES)), None)
        rows.append(dict(n=number, saved=int(saved) if saved.isdigit() else None, message=message[:120], current=sha == head,
                         restored_from=next((len(shas) - i for i, (other, _) in enumerate(shas) if other == taken), None) if taken else None,
                         auto=message.startswith(('Changes before', 'First version')),
                         published=False))
        if on_sale and not marked and plugin_git.git(folder, 'rev-parse', sha + '^{tree}', check=False).strip() == on_sale:
            rows[-1]['published'] = marked = True       # the newest version with what is on sale
    return dict(id=plugin_id, versions=rows)


def restore(plugin_id, number, *, busy=lambda: False):
    """{ok, n (the version the folder now is, a new one), from (the one it was taken from)}."""
    if type(number) is not int or number < 1:
        raise Failed('no_version')
    plugin_id, folder = _own_folder(plugin_id)
    _repository(folder)
    try:
        plugin_git.save_version(folder, 'Changes before restoring')
        shas = plugin_git.versions(folder)
        if number > len(shas):
            raise Failed('no_version')
        target = shas[len(shas) - number][0]
        plugin_git.keep_id(folder, target)
        plugin_git.git(folder, 'commit', '-q', '--allow-empty', '-m',
                       'Restore version %d\n\n%s %s' % (number, plugin_git.RESTORES, target))
    except (RuntimeError, plugin_git.GitMissing, OSError, plugin_git.UnsafeRepository):
        raise Failed('no_versions') from None
    except Exception as error:   # noqa: BLE001 - a git command that failed
        if isinstance(error, Failed):
            raise
        raise Failed('no_versions') from None
    now = time.time()
    import os
    os.utime(folder, (now, now))
    plugin_host.reload(plugin_id)
    return dict(ok=True, n=len(plugin_git.versions(folder)), **{'from': number})


_asked = {}
REFRESH_SECONDS = 60


def refresh_in_background(ids, now=time.time):
    """For plugins waiting in the registry's review: ask GitHub (Publisher.status, which keeps what it finds in the
    plugin's record) on a thread, at most once a minute for each, so the list itself never waits on the network."""
    import threading
    due = [i for i in ids if now() - _asked.get(i, 0) >= REFRESH_SECONDS]
    for plugin_id in due:
        _asked[plugin_id] = now()

    def run():
        for plugin_id in due:
            try:
                plugin_publishing.shared().status(plugin_id)
            except Exception:   # noqa: BLE001 - offline or signed out: asked again a minute later
                pass
    if due:
        threading.Thread(target=run, daemon=True).start()
    return due


def keep(plugin_id, *, wait=False):
    """After the AI made or changed a plugin here (install, reload): what the folder holds is kept as a version, so the
    one before it can be restored. Only a plugin made here (not an installed or official one); never fails the caller.
    A publish holds the same repository: while it runs nothing is saved (the next reload or publish saves).
    Returns the version, or None."""
    lock = plugin_publishing.shared().lock
    if not lock.acquire(blocking=wait):
        return None
    try:
        return _keep(plugin_id)
    except plugin_git.GitMissing:      # brought for the next time, and this version kept then; the caller does not wait
        threading.Thread(target=_keep_with_git, args=(plugin_id,), name='plugin-git', daemon=True).start()
        return None
    except Exception:   # noqa: BLE001 - a version that could not be kept must not undo the change itself
        return None
    finally:
        lock.release()


def _keep_with_git(plugin_id):
    if plugin_git.fetch_quietly():
        keep(plugin_id, wait=True)


def _keep(plugin_id):
    plugin_id, folder = _own_folder(plugin_id)
    if not plugin_dev_made(folder):
        return None
    from .agent.sessions import words_now
    asked = words_now()[0]
    said = '\n\n%s %s' % (plugin_git.ASKED, asked) if asked else ''
    plugin_git.ensure_repository(folder, 'First version' + said)
    return plugin_git.save_version(folder, 'Changes' + said)


def keep_first(plugin_id):
    """Before another version takes the place of one made here: Failed 'no_versions' when what is there could not be kept."""
    with plugin_publishing.shared().lock:
        try:
            _keep(plugin_id)
        except Exception:   # noqa: BLE001 - whatever kept it from being saved, it is not replaced
            raise Failed('no_versions') from None


def plugin_dev_made(folder):
    from . import plugin_dev
    return plugin_dev.made_here(folder)
