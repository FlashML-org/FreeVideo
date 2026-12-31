"""The tags a person gives their works: one record, the same for every browser and device.

`library-tags.json` in the installation holds {schema, record, rev, tags: [{id, name, color}], items: {work: [tag ids]},
former, off, gone}. A work is named as the page names it: `video:<library id>` or `image:<picture file>`; a card of the
library of characters, scenes and props (agent/cast.py) is `cast:<card id>`. The file is not in
the user-data folder: earlier versions of FreeVideo remove every JSON file there that is not one of the page's values.

A page says what was done, never the whole list, and changes are made one request at a time, so two devices at once
lose nothing. Each change may come again (a page that heard no answer sends it once more) and then changes nothing.

`record` names this record. A file that cannot be understood is put aside and another record begins; a page that knows
tags of the former one sees the other name and brings them over. What pages bring that they knew before (`old` changes)
adds, but undoes nothing done here: `former` keeps the names a tag had before it was renamed or deleted, with its id,
`off` the tags taken off each work, and `gone` the ids last deleted: a tag made, deleted and made again under the same
name in one request is not deleted when that request comes again. A record from before `gone` has none.
"""
import copy
import hashlib
import json
import logging
import re
import secrets
import threading
from pathlib import Path

from . import shared_file
from .long_paths import io_path

FILE = 'library-tags.json'
OLD_KEY = 'freevideo.library.tags'   # web/library_meta.js TAGS_KEY
COLORS = ('blue', 'green', 'amber', 'red', 'violet', 'grey')   # web/library_meta.js TAG_COLORS
_TAG_ID = re.compile(r'[A-Za-z0-9_-]{1,64}')
_WORK = re.compile(r'(?:video|image):[^\x00-\x1f\x7f\ud800-\udfff]{1,512}|cast:c[0-9a-f]{12}')   # a card: agent/cast.py CARD
_LOCK = threading.Lock()
GONE_KEPT = 500


def _root(folder):
    from .paths import data_root
    return Path(folder) if folder else data_root()


def _new(record=''):
    return dict(schema=1, record=record, rev=0, tags=[], items={}, former={}, off={})


def _whole(value):
    def texts(*values):
        return all(isinstance(text, str) for text in values)

    def lists(held):
        return isinstance(held, dict) and all(isinstance(ids, list) and texts(*ids) for ids in held.values())
    return (isinstance(value, dict) and texts(value.get('record')) and type(value.get('rev')) is int
            and isinstance(value.get('tags'), list)
            and all(isinstance(tag, dict) and texts(tag.get('id'), tag.get('name'), tag.get('color')) for tag in value['tags'])
            and lists(value.get('items')) and lists(value.get('off')) and lists(dict(gone=value.get('gone', [])))
            and isinstance(value.get('former'), dict) and texts(*value['former'].values()))


def _load(folder):
    """(its path, the record). OSError when it cannot be read or kept now. The caller holds _LOCK."""
    path = io_path(_root(folder) / FILE)
    try:
        value = json.loads(shared_file.read_text(path))
        if isinstance(value, dict) and type(value.get('schema')) is int and value['schema'] > 1:
            raise OSError('written by a newer version')     # left as it is: that version finds it again
        if _whole(value):
            return path, value
    except FileNotFoundError:
        value = _mirrored(folder)
        if value['tags']:
            _save(path, value)
        return path, value
    except (ValueError, RecursionError):
        pass
    data = path.read_bytes()
    aside = path.with_name('library-tags-unreadable-%s.json' % hashlib.sha256(data).hexdigest()[:8])
    aside.write_bytes(data)
    value = _new(secrets.token_hex(8))
    _save(path, value)
    logging.warning('[FreeVideo] The record of the tags could not be read; it is kept as %s.', aside.name)
    return path, value


def _mirrored(folder):
    """The first record: the tags an earlier version's page kept in its browser and copied to the user data, if any."""
    from . import user_store
    value = _new()
    try:
        kept = json.loads(user_store.get(OLD_KEY, folder=_root(folder) / 'user-data')['value'])
        _apply(value, [dict(tag, action='make', old=True) for tag in kept['tags']]
               + [dict(action='put', works=[work], add=ids, remove=[], old=True) for work, ids in kept['items'].items()])
        return value
    except (user_store.StoreError, ValueError, KeyError, TypeError, AttributeError):   # an OSError: the caller tries again
        return _new()


def _save(path, value):
    from .user_store import _save as save   # whole, flushed, and the folder's entry too
    value['record'] = value['record'] or secrets.token_hex(8)
    try:
        save(path, value)
    except OSError:
        for left in path.parent.glob(FILE + '.*.tmp'):
            left.unlink(missing_ok=True)
        raise


def _name(value):
    """A tag's name on one line; '' for none. Half an emoji, which a page can send, cannot be written to a file."""
    return ' '.join(value.split()).encode('utf-8', 'replace').decode('utf-8') if isinstance(value, str) else ''


def _set(held, work, ids):
    if ids:
        held[work] = ids
    else:
        held.pop(work, None)


def _apply(value, changes):
    """Make the changes in their order. Returns {id a page gave a tag: the id here}, for names that were here already."""
    tags, items, former, off, ids = value['tags'], value['items'], value['former'], value['off'], {}

    def named(name):
        return next((tag['id'] for tag in tags if tag['name'].lower() == name.lower()), None)
    for change in changes:
        action, old = change['action'], change.get('old') is True
        if action == 'put':
            add, remove = ([ids.get(one, one) for one in change[key]] for key in ('add', 'remove'))
            here = {tag['id'] for tag in tags}   # a tag deleted meanwhile is passed over
            for work in filter(_WORK.fullmatch, change['works']):
                had, was = items.get(work, []), off.get(work, [])
                new = [one for one in add if one in here and not (old and one in was)]
                _set(items, work, [one for one in dict.fromkeys(had + new) if one not in remove])
                _set(off, work, [one for one in dict.fromkeys(was + [one for one in remove if one in here])
                                 if one in remove or one not in new])
            continue
        if action not in ('make', 'rename', 'delete') or not _TAG_ID.fullmatch(change['id']):
            raise ValueError('Invalid change')
        identity = ids.get(change['id'], change['id'])
        tag, name = next((tag for tag in tags if tag['id'] == identity), None), _name(change.get('name'))
        if action == 'make':
            # An id that was here is this change come again, also when the tag was renamed or deleted since.
            if not name or tag or identity in former.values() or not old and identity in value.get('gone', ()):
                continue
            known = named(name) or (former.get(name.lower()) if old else None)
            if known:
                ids[identity] = known
            else:
                tags.append(dict(id=identity, name=name, color=change['color'] if change.get('color') in COLORS else 'grey'))
                former.pop(name.lower(), None)
        elif tag and (name or action == 'delete'):
            was = tag['name']
            if action == 'rename':
                tag['name'] = name
                former.pop(name.lower(), None)
            else:
                tags.remove(tag)
                value['gone'] = [*value.get('gone', ()), *dict.fromkeys((identity, change['id']))][-GONE_KEPT:]
                for held in (items, off):
                    for work, had in list(held.items()):
                        _set(held, work, [one for one in had if one != identity])
            if named(was) is None:
                former[was.lower()] = identity
    return ids


def read(rev=None, record=None, *, folder=None):
    """{record, rev, tags, items}, or only that it is still the `rev` of the `record` a page knows."""
    with _LOCK:
        value = _load(folder)[1]
    if (str(value['rev']), value['record']) == (rev, record):
        return dict(record=value['record'], rev=value['rev'], same=True)
    return {key: value[key] for key in ('record', 'rev', 'tags', 'items')}


def change(changes, *, folder=None):
    """Makes the changes (app/API.md), all or none, and returns the record as it is then with _apply's `ids`.
    ValueError for one that is no change."""
    if not isinstance(changes, list):
        raise ValueError('Invalid changes')
    with _LOCK:
        path, value = _load(folder)
        before = copy.deepcopy(value)
        try:
            ids = _apply(value, changes)
        except (KeyError, TypeError, AttributeError):
            raise ValueError('Invalid change') from None
        if value != before:
            value['rev'] += 1
            _save(path, value)
    return dict({key: value[key] for key in ('record', 'rev', 'tags', 'items')}, ids=ids)


def forget(works, *, folder=None):
    """These works were deleted for good: nothing of them stays in the record. Never raises."""
    try:
        works = set(works)
        with _LOCK:
            path, value = _load(folder)
            if works.isdisjoint(value['items']) and works.isdisjoint(value['off']):
                return
            for work in works:
                value['items'].pop(work, None)
                value['off'].pop(work, None)
            value['rev'] += 1
            _save(path, value)
    except OSError as error:
        logging.warning('[FreeVideo] The tags of a deleted creation could not be removed (%s).', type(error).__name__)


def add_routes(routes, folder=None):
    """GET and POST /freevideo/library/tags. ``folder``: an async call that says where the record is (the page's mock)."""
    import asyncio
    from aiohttp import web

    async def answer(work, *args):
        try:
            status, value = 200, await asyncio.to_thread(work, *args, folder=await folder() if folder else None)
        except ValueError:
            status, value = 400, dict(error='invalid_change')
        except OSError as error:
            logging.warning('[FreeVideo] The tags could not be read or written (%s).', type(error).__name__)
            status, value = 503, dict(error='unavailable')
        return web.json_response(value, status=status, headers={'Cache-Control': 'no-store'})

    @routes.get('/freevideo/library/tags')
    async def tags(request):
        return await answer(read, request.query.get('rev'), request.query.get('record'))

    @routes.post('/freevideo/library/tags')
    async def change_tags(request):
        try:
            body = await request.json()
        except ValueError:
            body = None
        return await answer(change, body.get('changes') if isinstance(body, dict) else None)
