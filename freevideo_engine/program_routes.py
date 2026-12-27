"""What programs on other computers may ask for (lan_programs): send a file, make a video or a picture, see how far it is,
stop it, take the result. Nothing else, and in a format of its own: it has no field that names a work, a character, a file
or a task of this computer, so a request cannot reach one, and a new field of the assistants' interface is not in it.

A task is an ordinary task of the job store whose client says which key asked (`task:program:<id>`, a name no assistant can
take). Its id here is made from the key's id and the task's, so nothing of this computer's own numbering is told, and
another key's task, one of this computer and none at all are the same answer.
"""
import asyncio
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import tempfile
import threading
import time

from . import lan_programs, proxy_identity
from .lan_programs import PREFIX

FOLDER = 'freevideo/programs'           # in the input folder: <id of the key>/<id of the file>.<suffix>
FILE_ID, KEY_ID = re.compile(r'f[0-9a-f]{24}'), re.compile(r'[0-9a-f]{16}')
STORE_BYTES = 2 * 1024 ** 3             # all files a key has sent and that are still kept
UNUSED_SECONDS, USED_SECONDS = 24 * 3600, 7 * 24 * 3600         # after it was sent: no task named it, or one did
UNFINISHED_MOST = 20
BODY_BYTES = 256 * 1024
LOOK_SECONDS, TIDY_SECONDS = 3, 3600
STILL_SECONDS = 60          # a file of which nothing arrives for this long is given up
ROLES = ('first', 'last', 'reference')
QUALITIES = ('fast', 'light', 'medium', 'high', 'max')
SHARED = ('prompt', 'width', 'height', 'aspect', 'seed')
FIELDS = dict(video=('kind', 'ref', 'files', 'seconds', 'quality', *SHARED), image=('kind', 'ref', 'files', *SHARED))
ENDED = ('succeeded', 'failed', 'cancelled', 'interrupted')
STATES = dict(waiting='waiting', queued='waiting', running='running', cancelling='running', succeeded='done', failed='failed',
              interrupted='failed', cancelled='canceled')


class Refused(Exception):
    def __init__(self, status, code, message, action=''):
        super().__init__(message)
        self.status, self.value = status, dict(code=code, message=message, **({'next_action': action} if action else {}))


def closed():
    return Refused(403, 'programs_not_allowed', 'Programs on other computers are not allowed to use this FreeVideo.',
                   'On the computer that runs FreeVideo, open the launcher, go to Settings > Environment and turn on "Allow programs on other computers"; '
                   'on a server without a screen, run: freevideo programs on')


def missing():
    return Refused(404, 'not_found', 'There is no such task or file.')


def wrong(field, needs):
    return Refused(422, 'invalid_request', '%s: %s' % (field, needs), 'GET %s for what can be sent.' % PREFIX)


def client(key):
    return 'task:program:' + key


def shown_id(key, identity):
    return 't' + hmac.new(key.encode(), identity.encode(), hashlib.sha256).hexdigest()[:24]


def folder(input_root, key):
    return Path(input_root) / FOLDER / key


def kept(input_root, key):
    """{id of the file: its path} of what this key has sent."""
    try:
        with os.scandir(folder(input_root, key)) as entries:
            return {name: Path(entry.path) for entry in entries
                    if entry.is_file(follow_symlinks=False) and FILE_ID.fullmatch(name := entry.name.partition('.')[0])}
    except FileNotFoundError:
        return {}


def task(body, files):
    """The job store's request for a program's, checked against this format; `files` as kept() gives them."""
    if not isinstance(body, dict):
        raise wrong('body', 'a JSON object')
    kind = body.get('kind')
    if not isinstance(kind, str) or kind not in FIELDS:
        raise wrong('kind', 'video or image')
    for name in body:
        if name not in FIELDS[kind]:
            raise wrong(str(name)[:40], 'not a field of a %s request' % kind)
    if not isinstance(body.get('prompt'), str) or not body['prompt'].strip():
        raise wrong('prompt', 'what it shows, as text')         # the assistants' form can name another task here
    for name in ('width', 'height', 'seconds', 'seed'):
        if name in body and (type(body[name]) not in (int, float)):
            raise wrong(name, 'a number')
    for name in ('aspect', 'quality'):
        if name in body and not isinstance(body[name], str):
            raise wrong(name, 'text')
    ref = body.get('ref')
    if ref is not None and not (isinstance(ref, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,127}', ref)):
        raise wrong('ref', 'letters, digits and . _ : -, at most 128')
    rows = body.get('files', [])
    if not isinstance(rows, list) or len(rows) > 16:
        raise wrong('files', 'a list of at most 16')
    if body.get('quality', 'light') not in QUALITIES:
        raise wrong('quality', 'one of ' + ', '.join(QUALITIES))
    named = []
    for row in rows:
        if (not isinstance(row, dict) or set(row) - {'file', 'as'} or not isinstance(row.get('file'), str)
                or row.get('as', 'reference') not in (ROLES if kind == 'video' else ('reference',))):
            raise wrong('files', 'rows of {"file": ID%s}' % (', "as": "first", "last" or "reference"' if kind == 'video' else ''))
        if row['file'] not in files:
            raise missing()
        path = files[row['file']]
        named.append((row.get('as', 'reference'), '%s/%s/%s' % (FOLDER, path.parent.name, path.name)))
    value = {name: body[name] for name in (*SHARED, 'seconds', 'quality') if name in body}
    value['kind'] = 'generate' if kind == 'video' else 'image'
    if kind == 'image':
        if named:
            value['images'] = [name for _, name in named]
        return value, ref
    media = {}
    for role, name in named:
        if role == 'reference':
            media.setdefault('references', []).append(name)
        elif role in media:
            raise wrong('files', 'one file as "%s"' % role)
        else:
            media[role] = name
    if media:
        value['media'] = media
    return value, ref


def instructions(sizes):
    return dict(
        name='FreeVideo', version=1,
        about='Make videos and pictures on this computer. Every request carries the header Authorization: Bearer KEY.',
        requests=[
            dict(request='POST %s/files' % PREFIX, does='Send a picture, a video or a sound to use in a task: one multipart/form-data part named "file".',
                 answers='{"id": "f...", "kind": "image"}. Kept for a day, or for a week once a task has used it.'),
            dict(request='POST %s/jobs' % PREFIX, does='Make a video or a picture.', body=dict(
                kind='"video" or "image"', prompt='What it shows, in any language.', seconds='A video\'s length. 10 when left out.',
                aspect='Its shape, such as "16:9", or width and height in pixels.', quality='A video: ' + ', '.join(QUALITIES) + '. light when left out.',
                seed='A whole number, for the same result again.',
                files='[{"file": "f...", "as": "first"}]: a video\'s first or last picture, or a "reference" to follow. A picture takes references only.',
                ref='A name of your own for this request: sent again with the same one, it is not made twice.'),
                answers='{"id": "t...", "status": "waiting"}'),
            dict(request='GET %s/jobs/ID' % PREFIX, does='How far it is: waiting (ahead: tasks before it), running (progress: 0 to 1), done, failed or canceled.'),
            dict(request='POST %s/jobs/ID/cancel' % PREFIX, does='Stop it.'),
            dict(request='GET %s/jobs/ID/result' % PREFIX, does='The finished video or picture itself.')],
        video=dict(sizes=sizes, seconds=dict(least=1.625, most=7200)),
        limits=dict(unfinished_tasks=UNFINISHED_MOST, files_bytes=STORE_BYTES))


class Programs:
    def __init__(self, server, engine):
        self.server, self.engine, self.look = server, engine, None
        self.watching, self.counting, self.wake = threading.Lock(), threading.Lock(), threading.Event()
        self.sending = {}       # a key's id: its lock. One file at a time, since what is kept is counted as it comes in
        self.ending = {}        # a key's id: whether it has ended, look by look
        self.copies = {}        # a work: the copy of it that is being sent, one however many ask for it

    @property
    def jobs(self):
        jobs = getattr(self.server, '_freevideo_agent', None)
        if jobs is None:
            raise Refused(503, 'not_ready', 'FreeVideo is not ready to take tasks.', 'Try again in a moment.')
        return jobs

    def mine(self, key):
        return [row for row in self.jobs.rows() if row.get('client') == client(key)]

    def find(self, key, identity):
        for row in self.mine(key):
            if hmac.compare_digest(shown_id(key, row['id']), identity):
                return row
        raise missing()

    def view(self, key, row):
        state = STATES.get(row['status'], 'waiting')
        value = dict(id=shown_id(key, row['id']), kind='video' if row['kind'] == 'generate' else 'image', status=state)
        if state == 'waiting':
            seen = self.jobs.queue_view(wait=False)
            if seen is not None and row['id'] in seen['ahead']:
                value['ahead'] = seen['ahead'][row['id']]['count']
        elif state == 'running':
            share = (self.jobs.progress(row) or {}).get('fraction')
            if isinstance(share, (int, float)):
                value['progress'] = round(min(1., max(0., share)), 3)
        elif state == 'failed':
            value['error'] = self.reason(row)
        return value

    @staticmethod
    def reason(row):
        """The general sentence of what stopped it: what the program said may name something of this computer."""
        from .agent import errors
        code = (row.get('error') or {}).get('code')
        code = code if code in errors.ERRORS else 'internal_error'
        return dict(code=code, message=errors.ERRORS[code][2])

    def result(self, key, identity):
        """The finished file of a task."""
        row = self.find(key, identity)
        if row['status'] != 'succeeded':
            if STATES.get(row['status']) in ('waiting', 'running'):
                raise Refused(409, 'not_finished', 'This task is not finished yet.', 'GET %s/jobs/%s until status is done.' % (PREFIX, identity))
            raise missing()
        value = row.get('result') or {}
        made = value.get('video') if row['kind'] == 'generate' else value
        name = made.get('file') if isinstance(made, dict) else None
        if not isinstance(name, str):
            raise missing()
        try:
            path = (self.jobs.port.output_path if row['kind'] == 'generate' else self.jobs.port.input_path)(name)
            if path.is_symlink() or not path.is_file():
                raise missing()
        except (OSError, ValueError):
            raise missing() from None
        return path

    def submit(self, key, body):
        from . import canvas_origin
        from .agent import errors
        value, ref = task(body, kept(self.jobs.port.input_root, key))
        with self.counting:
            if sum(row['status'] not in ENDED for row in self.mine(key)) >= UNFINISHED_MOST:
                raise Refused(429, 'too_many_tasks', 'There are already %d unfinished tasks.' % UNFINISHED_MOST, 'Wait for one to end, or cancel one.')
            said = canvas_origin.DEVICE.set(True)       # another device wrote these words
            session = errors.SESSION.set(None)
            try:
                row = self.jobs.submit_request(value, client=client(key), key=ref)[0][0]
            finally:
                errors.SESSION.reset(session)
                canvas_origin.DEVICE.reset(said)
        self.watch()
        return self.view(key, row)

    def tidy(self, now=None):
        """Remove the files nobody needs any more, of every key there was. Whether any is left."""
        now = time.time() if now is None else now
        root = Path(self.jobs.port.input_root) / FOLDER
        used = json.dumps([row.get('spec') for row in self.jobs.rows() if str(row.get('client')).startswith('task:program:')])
        try:
            keys = [entry.name for entry in os.scandir(root) if KEY_ID.fullmatch(entry.name) and entry.is_dir(follow_symlinks=False)]
        except OSError:
            return False
        left = False
        for key in keys:
            for identity, path in kept(self.jobs.port.input_root, key).items():
                try:
                    if now - path.stat().st_mtime > (USED_SECONDS if identity in used else UNUSED_SECONDS):
                        path.unlink()
                    else:
                        left = True
                except OSError:
                    left = True
            for path in folder(self.jobs.port.input_root, key).glob('.program-*'):      # an upload that a stopped FreeVideo left
                try:
                    if path.is_dir() and not path.is_symlink():
                        if now - path.stat().st_mtime > UNUSED_SECONDS:
                            shutil.rmtree(path)
                        else:
                            left = True
                except OSError:
                    left = True
        return left

    async def receive(self, key, request):
        """A file into this key's folder, looked at before it is kept: a real picture, video or sound."""
        from .agent import media
        root = Path(self.jobs.port.input_root)
        ending = lan_programs.Ending(self.engine)

        async def arriving(work):
            """What `work` reads of the request; given up when nothing comes, or once the key has ended."""
            reading, since = asyncio.ensure_future(work), time.monotonic()
            try:
                while not (await asyncio.wait({reading}, timeout=LOOK_SECONDS))[0]:
                    if await asyncio.to_thread(ending.ended, key, unread_too=True):
                        raise closed()
                    if time.monotonic() - since > STILL_SECONDS:
                        raise Refused(408, 'too_slow', 'Nothing more of the file arrived.', 'Send it again.')
                return reading.result()
            finally:
                reading.cancel()
        await asyncio.to_thread(self.tidy)
        async with self.sending.setdefault(key, asyncio.Lock()):
            here = folder(root, key)
            here.mkdir(parents=True, exist_ok=True)
            room = STORE_BYTES - sum(path.stat().st_size for path in kept(root, key).values())
            if request.content_type != 'multipart/form-data':
                raise wrong('body', 'multipart/form-data with one part named "file"')
            with tempfile.TemporaryDirectory(prefix='.program-', dir=here) as temporary:
                reader = await request.multipart()
                part = await arriving(reader.next())
                if part is None or part.name != 'file':
                    raise wrong('file', 'one part of this name')
                suffix = Path(part.filename or '').suffix.lower()
                target, size = Path(temporary) / ('media' + (suffix if re.fullmatch(r'\.[a-z0-9]{1,5}', suffix) else '')), 0
                with target.open('xb') as out:
                    while chunk := await arriving(part.read_chunk(256 * 1024)):
                        size += len(chunk)
                        if size > room:
                            raise Refused(413, 'too_large', 'The files sent so far would take more than %d GB together.' % (STORE_BYTES // 1024 ** 3),
                                          'Files are removed by themselves a day after they were sent, or a week when a task has used them.')
                        await asyncio.to_thread(out.write, chunk)
                try:
                    info, suffix = await asyncio.to_thread(media.validate_upload, target)
                except Exception:  # noqa: BLE001 - whatever a decoder says about it, it is not a file to use
                    raise Refused(422, 'invalid_media', 'This is not a picture, a video or a sound that can be read.') from None
                identity = 'f' + secrets.token_hex(12)
                os.replace(target, here / (identity + suffix))
            self.watch()
            return dict(id=identity, kind=info['kind'])

    # Tasks of a key that is no longer the one --------------------------------------------------------------
    def left(self):
        return [row for row in self.jobs.rows() if str(row.get('client')).startswith('task:program:') and row['status'] not in ENDED]

    def drop(self):
        """Tasks that still wait and whose key has ended are cancelled; one that runs goes on. Whether any is left to watch."""
        rows = self.left()
        if not rows:
            self.ending = {}
            return False
        # Only the keys of these rows are kept: looks count when they follow one another.
        self.ending = {key: self.ending.get(key) or lan_programs.Ending(self.engine) for key in {row['client'].rpartition(':')[2] for row in rows}}
        gone = {client(key): ending.ended(key) for key, ending in self.ending.items()}
        for row in rows:
            if row['status'] in ('waiting', 'queued') and gone.get(row['client']):
                try:
                    self.jobs.cancel(row['id'])
                except Exception as error:  # noqa: BLE001 - it is tried again in a moment
                    logging.getLogger(__name__).warning('[FreeVideo] A task of an ended key could not be cancelled (%s).', type(error).__name__)
        return True

    def watch(self):
        with self.watching:
            self.wake.set()
            if self.look is None:
                self.look = threading.Thread(target=self._watch, name='FreeVideo programs', daemon=True)
                self.look.start()

    def _watch(self):
        # Looks often while a task of another computer is unfinished, once an hour while files are kept, and ends when there is
        # neither; the next request starts it again.
        tidied, files = None, True
        while True:
            try:
                busy = self.drop()
                if tidied is None or time.monotonic() - tidied >= TIDY_SECONDS:
                    tidied, files = time.monotonic(), self.tidy()
                if not busy:
                    with self.watching:
                        if not files and not self.wake.is_set() and not self.left():
                            self.look = None
                            return
                    if self.wake.wait(TIDY_SECONDS):
                        tidied = None
                self.wake.clear()
            except Exception as error:  # noqa: BLE001
                logging.getLogger(__name__).warning('[FreeVideo] The tasks of other computers could not be looked at (%s).', type(error).__name__)
            time.sleep(LOOK_SECONDS)

    # A finished work on its way ----------------------------------------------------------------------------
    async def clean(self, path):
        """(the file to send, what to call once it is sent): the work itself, or a copy without what was asked for written into it
        (one this computer had made before says its own words there). Everybody who reads the same work reads one copy."""
        from .comfy_metadata import remove_leftovers, without_graph
        entry = self.copies.get(path)
        if entry is not None and entry['made'].done() and (entry['made'].exception() or not entry['made'].result().is_file()):
            entry = None        # it was taken away since, or could not be made
        if entry is None:
            copy = path.with_name('.download-' + os.urandom(16).hex() + path.suffix.lower())
            entry = self.copies[path] = dict(readers=0, copy=copy, made=asyncio.ensure_future(
                asyncio.to_thread(lambda: remove_leftovers([path.parent]) or without_graph(path, copy))))
        entry['readers'] += 1

        async def sent():
            entry['readers'] -= 1
            if entry['readers'] == 0:
                if self.copies.get(path) is entry:
                    del self.copies[path]
                await asyncio.wait({entry['made']})         # a copy that is still being written cannot be taken away yet
                entry['made'].exception()
                await asyncio.to_thread(entry['copy'].unlink, missing_ok=True)
        try:
            return await asyncio.shield(entry['made']), sent
        except BaseException:
            await asyncio.shield(sent())
            raise


def register(server=None, *, engine=None):
    from aiohttp import web
    from . import host
    if server is None:
        server = host.server()
    if server is None or getattr(server, '_freevideo_programs', None) is not None:
        return
    if engine is None:
        from .comfy_bridge import installation_root
        engine = installation_root()
    programs = server._freevideo_programs = Programs(server, engine)
    if getattr(server, '_freevideo_agent', None) is not None:
        programs.watch()        # tasks and files from before a restart
    routes = server.routes
    headers = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'}

    def guarded(work):
        async def answer(request):
            from .agent.jobs import JobError
            from .agent.spec import SpecError
            try:
                key = proxy_identity.program(request)
                if not KEY_ID.fullmatch(key):
                    raise closed()
                value = await work(request, key)
                return value if isinstance(value, web.StreamResponse) else web.json_response(value, headers=headers)
            except Refused as error:
                status, value = error.status, error.value
            except SpecError as error:
                row = error.errors[0]
                status, value = 422, dict(code='invalid_request', message='%s: %s' % (str(row['path']).strip('/')[:80], str(row['allowed'])[:400]),
                                          next_action='GET %s for what can be sent.' % PREFIX)
            except JobError as error:
                shown = error.view()
                status, value = error.status, dict(code=shown['code'], message=Programs.reason(dict(error=shown))['message'])
            except web.HTTPException:
                raise
            except Exception as error:  # noqa: BLE001 - never a path, a name or a trace
                logging.getLogger(__name__).warning('[FreeVideo] A request of another computer failed (%s).', type(error).__name__, exc_info=True)
                status, value = 500, dict(code='internal_error', message='FreeVideo could not answer this.')
            return web.json_response(dict(error=value), status=status, headers=headers)
        return answer

    @routes.get(PREFIX)
    @guarded
    async def about(request, key):
        return instructions(await asyncio.to_thread(sizes, programs.jobs.port))

    @routes.post(PREFIX + '/files')
    @guarded
    async def files(request, key):
        return web.json_response(await programs.receive(key, request), status=201, headers=headers)

    @routes.post(PREFIX + '/jobs')
    @guarded
    async def make(request, key):
        data = bytearray()
        async for chunk in request.content.iter_chunked(65536):
            data += chunk
            if len(data) > BODY_BYTES:
                raise Refused(413, 'too_large', 'The request is too long.')
        try:
            body = json.loads(data)
        except (ValueError, RecursionError):
            raise wrong('body', 'JSON in UTF-8') from None
        return web.json_response(await asyncio.to_thread(programs.submit, key, body), status=201, headers=headers)

    @routes.get(PREFIX + '/jobs/{id}')
    @guarded
    async def one(request, key):
        return await asyncio.to_thread(lambda: programs.view(key, programs.find(key, request.match_info['id'])))

    @routes.post(PREFIX + '/jobs/{id}/cancel')
    @guarded
    async def cancel(request, key):
        def stop():
            row = programs.find(key, request.match_info['id'])
            programs.jobs.cancel(row['id'])
            return programs.view(key, row)
        return await asyncio.to_thread(stop)

    @routes.get(PREFIX + '/jobs/{id}/result')
    @guarded
    async def result(request, key):
        path = await asyncio.to_thread(programs.result, key, request.match_info['id'])
        clean, sent = await programs.clean(path)

        class Sent(web.FileResponse):
            async def prepare(self, request):
                try:
                    return await super().prepare(request)
                finally:
                    await asyncio.shield(sent())
        return Sent(clean, headers={**headers, 'Content-Disposition': 'attachment; filename="freevideo%s"' % path.suffix.lower()})


def sizes(port):
    """The video sizes this computer offers, without its name, its card or its memory; [] while they are worked out."""
    table = port.capability_snapshot({})
    return [dict(width=row['width'], height=row['height']) for row in table.get('sizes') or () if table.get('status') == 'ready']
