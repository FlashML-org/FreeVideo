"""The user's writing styles, one list for every place that chooses them for the prompt enhancement (prompt_vlm.skills).

A style is a name and a text, written in the page or read from a .md or .txt file; one JSON file each under the engine's own
data folder. Deleting only marks it: it leaves the list at once, can be put back for KEPT_DAYS, and is then removed for good.

Under /freevideo/skills/v1, for this computer's page and the devices the user let in:
- GET    ''                 {skills: [{id, name, text, rev, updated_at, bytes, source, editable}], limits}, by name. source is 'mine', or
                            who else brings it (SOURCES): such a one cannot be changed, only copied. 'builtin' is there
                            once for each language, with lang 'zh' or 'en': the page lists those of its own. 'plugin' has the
                            plugin {id, name, i18n} it came with, and names {language: name}
- POST   ''                 {name, text} or {file, text}: made, or read in from a file of that name -> 201 the style. A name that is
                            taken gets a number
- PUT    /{id}              {name?, text?, rev}: changed; 409 stale_revision with the style as it is now when rev is an older one, 410
                            deleted where it can still be put back
- DELETE /{id}              marked deleted
- POST   /{id}/restore      put back
A write carries X-FreeVideo-Canvas: 1. An error is {error: {code}}; no name or text is ever logged.
"""
from contextlib import suppress
import json
import logging
import re
import secrets
import threading
import time
from pathlib import Path, PurePosixPath

from . import plugin_skills, skill_builtin
from .prompt_vlm import skills

PREFIX = '/freevideo/skills/v1'
HEADER = 'X-FreeVideo-Canvas'
ID = re.compile(r'w[0-9a-f]{12}')
MOST = 1000             # that can be chosen, and as many again that are deleted and can be put back
KEPT_DAYS = 30
BESIDES = 1000          # of a heading that is read for a name
KINDS = ('.md', '.txt', '.markdown')
SOURCES = [skill_builtin.rows, plugin_skills.rows]      # functions giving further rows {id, name, text, source, lang?}, read each time the list is
_LOCK = threading.RLock()


class SkillError(Exception):
    def __init__(self, status, code, **facts):
        super().__init__(code)
        self.status, self.code, self.facts = status, code, facts


def root(folder=None):
    if folder is not None:
        return Path(folder)
    from .paths import data_root
    return data_root() / 'skills'


def _path(identity, folder):
    from .long_paths import io_path
    if not isinstance(identity, str) or not ID.fullmatch(identity):
        raise SkillError(404, 'absent')
    return io_path(root(folder) / (identity + '.json'))


def _no_number(word):
    raise ValueError(word)      # NaN, Infinity: no page can read the list they are in


def _load(path):
    """The record, or None when there is none or the file is no whole one (it is left as it is). OSError: not readable now."""
    try:
        record = json.loads(path.read_bytes(), parse_constant=_no_number)
    except FileNotFoundError:
        return None
    except (ValueError, RecursionError):
        return None
    try:
        json.dumps(record, ensure_ascii=False).encode('utf-8')
    except UnicodeEncodeError:       # half an emoji, which only another program can have put there
        return None
    whole = (isinstance(record, dict) and record.get('id') == path.stem and all(isinstance(record.get(key), str) for key in ('name', 'text'))
             and type(record.get('rev')) is int and all(type(record.get(key, 0)) in (int, float) and 0 <= record.get(key, 0) < 1e12     # 1e999 is read as Infinity
                                                         for key in ('created_at', 'updated_at', 'deleted_at')))
    return record if whole else None


def _write(record, folder):
    from .monitoring import save
    save(_path(record['id'], folder), record, plain_paths=False, durable=True)
    return record


def _need(identity, folder, *, deleted=False):
    """The record; one marked deleted counts only where `deleted` says so."""
    record = _load(_path(identity, folder))
    if record is None:
        raise SkillError(404, 'absent')
    if record.get('deleted_at') and not deleted:
        raise SkillError(410, 'deleted')
    return record


def view(record):
    return dict(id=record['id'], name=record['name'], text=record['text'], rev=record['rev'], updated_at=record.get('updated_at', 0),
                bytes=len(record['text'].encode('utf-8')), source='mine', editable=True)


def _records(folder, now):
    from .long_paths import io_path
    rows = []
    try:
        paths = sorted(io_path(root(folder)).glob('w*.json'))
    except OSError:
        return rows
    for path in paths:
        if not ID.fullmatch(path.stem):
            continue
        try:
            record = _load(path)
            if record is not None and record.get('deleted_at') and now - record['deleted_at'] > KEPT_DAYS * 86400:
                path.unlink(missing_ok=True)
                continue
        except OSError:
            continue     # not readable now: listed again next time
        if record is not None:
            rows.append(record)
    return rows


def sweep(folder=None):
    """What a write left when the process stopped halfway: gone as the page service starts, before any write."""
    from .long_paths import io_path
    with suppress(OSError):
        for path in io_path(root(folder)).glob('w*.tmp'):
            with suppress(OSError):
                path.unlink()


def listing(*, folder=None, now=None):
    """Every style that can be chosen, by name: the user's own, then what SOURCES bring."""
    with _LOCK:
        mine = [view(record) for record in _records(folder, now or time.time()) if not record.get('deleted_at')]
    others = []
    for source in list(SOURCES):
        try:
            others += [dict(id=row['id'], name=row['name'], text=row['text'], rev=0, updated_at=0, bytes=len(row['text'].encode('utf-8')),
                            source=row['source'], editable=False, **{key: row[key] for key in ('lang', 'names', 'plugin') if row.get(key)}) for row in source()]
        except Exception as error:  # noqa: BLE001 - the user's own are listed whatever is wrong with the others
            logging.warning('[FreeVideo] Some writing styles could not be read (%s).', type(error).__name__)
    return sorted(mine, key=lambda row: (row['name'].casefold(), row['id'])) + others


def _text(value):
    if not isinstance(value, str) or '\0' in value:
        raise SkillError(400, 'bad_text')
    try:
        size = len(value.encode('utf-8'))
    except UnicodeEncodeError:      # half an emoji cannot be kept
        raise SkillError(400, 'bad_text') from None
    if size > skills.BYTES:
        raise SkillError(413, 'too_large', limit=skills.BYTES, size=size)
    return value


def _name(value):
    name = ' '.join(skills.plain(value[:BESIDES]).split()) if isinstance(value, str) else ''
    try:
        name.encode('utf-8')
    except UnicodeEncodeError:
        name = ''
    if not name:
        raise SkillError(400, 'bad_name')
    return name[:skills.NAME].rstrip()


def _free(name, folder, now, own=None):
    """`name`, with a number after it when another style of the user has it."""
    taken = {record['name'].casefold() for record in _records(folder, now) if not record.get('deleted_at') and record['id'] != own}
    found, number = name, 2
    while found.casefold() in taken:
        end = ' %d' % number
        found, number = name[:skills.NAME - len(end)].rstrip() + end, number + 1
    return found


def name_in(file, text):
    """What to call a style read from a file: the name its head gives, its first heading, or the file's own name."""
    text = text.replace('\r\n', '\n')
    rest = skills.body(text)
    body = rest.strip().split('\n', 1)[0]
    said = [line.split(':', 1)[1].strip().strip('\'"') for line in text[:len(text) - len(rest)].split('\n') if re.match(r'name[ \t]*:', line)]
    if re.match(r'#{1,3}[ \t]', body):
        said.append(body.strip('# \t'))
    # One that is only marks, which a name cannot keep, is passed over.
    return next((name for name in said if skills.plain(name[:BESIDES]).strip()), PurePosixPath(file.replace('\\', '/')).stem)


def _room(folder, now, most):
    """For one more; deleting one makes it at once."""
    if sum(not record.get('deleted_at') for record in _records(folder, now)) >= most:
        raise SkillError(413, 'too_many', limit=MOST)


def create(value, *, folder=None, now=None):
    if not isinstance(value, dict) or set(value) not in ({'name', 'text'}, {'file', 'text'}):
        raise SkillError(400, 'invalid_request')
    text = _text(value['text'])
    if 'file' in value:
        if not isinstance(value['file'], str) or PurePosixPath(value['file'].lower()).suffix not in KINDS:
            raise SkillError(400, 'bad_file')
        text = text.removeprefix('\ufeff')
        if not text.strip():
            raise SkillError(400, 'empty_file')
        try:
            name = _name(name_in(value['file'], text))
        except SkillError:
            name = 'Skill'
    else:
        name = _name(value['name'])
    now = now or time.time()
    with _LOCK:
        _room(folder, now, MOST)
        return view(_write(dict(id='w' + secrets.token_hex(6), name=_free(name, folder, now), text=text, rev=1, created_at=now, updated_at=now), folder))


def change(identity, value, *, folder=None, now=None):
    if not isinstance(value, dict) or not {'rev'} < set(value) <= {'rev', 'name', 'text'} or type(value['rev']) is not int:
        raise SkillError(400, 'invalid_request')
    now = now or time.time()
    with _LOCK:
        record = _need(identity, folder)
        if value['rev'] != record['rev']:
            raise SkillError(409, 'stale_revision', skill=view(record))
        changed = dict(record)
        if 'text' in value:
            changed['text'] = _text(value['text'])
        if 'name' in value:
            changed['name'] = _free(_name(value['name']), folder, now, own=identity)
        if changed == record:
            return view(record)
        return view(_write(dict(changed, rev=record['rev'] + 1, updated_at=now), folder))


def delete(identity, *, folder=None, now=None):
    now = now or time.time()
    with _LOCK:
        record = _need(identity, folder, deleted=True)
        if not record.get('deleted_at'):         # twice, from two pages, is no error and does not begin its days again
            _write(dict(record, deleted_at=now), folder)
            gone = sorted((row for row in _records(folder, now) if row.get('deleted_at')), key=lambda row: row['deleted_at'])
            for row in gone[:-MOST]:             # or making and deleting over and over fills the disk
                with suppress(OSError):
                    _path(row['id'], folder).unlink(missing_ok=True)
    return dict(deleted=identity)


def restore(identity, *, folder=None, now=None):
    """Put back; one that is there already stays as it is, so an undo pressed twice is no error."""
    now = now or time.time()
    with _LOCK:
        record = _need(identity, folder, deleted=True)
        if not record.get('deleted_at'):
            return view(record)
        _room(folder, now, 2 * MOST)             # an undo is not refused because others were made since
        record = {key: item for key, item in record.items() if key != 'deleted_at'}
        name = _free(record['name'], folder, now, own=identity)
        return view(_write(dict(record, name=name, rev=record['rev'] + (name != record['name'])), folder))


def register(server=None, *, folder=None):
    import asyncio
    from aiohttp import web
    if server is None:
        from . import host
        server = host.server()
    if server is None or getattr(server, '_freevideo_skill_store', False):
        return
    server._freevideo_skill_store = True
    from .user_store import StoreError, _read_json, writes_allowed

    def reply(value, status=200):
        return web.json_response(value, status=status, headers={'Cache-Control': 'no-store'})

    async def answered(request, work, *, write=True, status=200):
        from .agent import access
        from .agent.jobs import JobError
        try:
            access.check(request, local=True, lan=True)
            if write and (request.headers.get(HEADER) != '1' or not writes_allowed(request)):
                raise SkillError(403, 'forbidden')
            return reply(await work(), status)
        except JobError:
            return reply(dict(error=dict(code='forbidden')), 403)
        except (SkillError, StoreError) as error:
            return reply(dict(error=dict(code=error.code, **error.facts)), error.status)
        except OSError as error:
            logging.warning('[FreeVideo] Writing styles could not be read or written (%s).', type(error).__name__)
            return reply(dict(error=dict(code='unavailable')), 503)

    @server.routes.get(PREFIX)
    async def skill_list(request):
        async def work():
            return dict(skills=await asyncio.to_thread(listing, folder=folder),
                        limits=dict(bytes=skills.BYTES, read=skills.READ, worth=skills.WORTH, name=skills.NAME, chosen=skills.MOST))
        return await answered(request, work, write=False)

    @server.routes.post(PREFIX)
    async def skill_create(request):
        async def work():
            return await asyncio.to_thread(create, await _read_json(request, skills.BYTES), folder=folder)
        return await answered(request, work, status=201)

    @server.routes.put(PREFIX + '/{id}')
    async def skill_change(request):
        async def work():
            return await asyncio.to_thread(change, request.match_info['id'], await _read_json(request, skills.BYTES), folder=folder)
        return await answered(request, work)

    @server.routes.delete(PREFIX + '/{id}')
    async def skill_delete(request):
        async def work():
            return await asyncio.to_thread(delete, request.match_info['id'], folder=folder)
        return await answered(request, work)

    @server.routes.post(PREFIX + '/{id}/restore')
    async def skill_restore(request):
        async def work():
            return await asyncio.to_thread(restore, request.match_info['id'], folder=folder)
        return await answered(request, work)

    sweep(folder)
    with suppress(OSError):      # those deleted long ago go when the page service starts too, not only when somebody looks
        with _LOCK:
            _records(folder, time.time())
