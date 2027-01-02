"""/freevideo/private/: the private folder (private_folder), for a page of FreeVideo opened on this computer and nobody else.

A phone or another device, an assistant's token, a plugin's page and a page of another address get 404 for every one of
these, whether the folder is locked or not, and no other route knows of the folder. Reading what is inside takes two things
together: a cookie scripts cannot read, and a value the page holds in its memory only and sends as a header. Cookies do not
tell ports apart, so another program's page on this computer may be sent the first; it never sees the second. Pictures and
films cannot send a header: each gets an address of its own, made up at random, good with the cookie until the folder is
locked or nobody has read it for a while.

It locks by itself: a while after the last use or the last page, when the computer has slept, and with the program.

FREEVIDEO_PRIVATE_FOLDER=0 takes it away.
"""
import asyncio
import json
import logging
import os
import re
import secrets
import time

ROOT = '/freevideo/private'
COOKIE, PASS = 'freevideo_private', 'X-FreeVideo-Private'
SEEN = 'freevideo_private_moved'      # Folder.moved as this browser last had it
UNUSED_SECONDS, NO_PAGE_SECONDS, ADDRESS_SECONDS = 15 * 60, 60, 10 * 60
TICK, SLEPT_SECONDS, LEFT_TICKS = 5., 60, 12
MOST_BODY, CHUNK, MOST_MOVED = 16 * 1024, 1 << 20, 50
STATUS = {'wrong': 422, 'wait': 429, 'busy': 429, 'keys_changed': 409, 'keys_damaged': 409, 'made': 409, 'not_made': 409, 'not_empty': 409,
          'leftovers': 409, 'broken_files': 409, 'unread_files': 409, 'newer_files': 409,
          'not_deleted': 409, 'gone': 404, 'unusable': 409}
WORK = re.compile(r'\d{4}-\d{2}-\d{2}/[0-9a-f]{32}|freevideo-image/[A-Za-z0-9.-]{1,80}')     # as the library names a film, and a picture
HEADERS = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer',
           'Cross-Origin-Resource-Policy': 'same-origin'}


def enabled():
    return os.environ.get('FREEVIDEO_PRIVATE_FOLDER') != '0'


def _from_here(request):
    """From this computer, to an address of its own, and nothing stands between."""
    from . import proxy_identity
    from .page_service import host_name, loopback
    from .service_work import FORWARDED
    return not (any(name in request.headers for name in (proxy_identity.HEADER, proxy_identity.PEER, *FORWARDED, 'X-Real-IP', 'Authorization', 'X-FreeVideo-Agent'))
                or not loopback(request.remote or '') or not loopback(host_name(request.host)))


def here(request):
    """A page of ours on this computer: the address it asks and the one it was opened at are the same."""
    from .page_service import same_origin
    if not _from_here(request):
        return False
    if request.headers.get('Sec-Fetch-Site', 'same-origin') != 'same-origin':
        return False
    return same_origin(request) and ('Origin' in request.headers or request.method in ('GET', 'HEAD'))


def _same(one, other):
    return secrets.compare_digest(one.encode('utf-8', 'replace'), other.encode('utf-8', 'replace'))


class Gate:
    """Who may read while the folder is unlocked."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.end()

    def end(self):
        self._passes, self._addresses = {}, {}      # {cookie: {pass}}, {address: [cookie, work, role, last read]}

    def begin(self, cookie):
        """(cookie, pass): the browser's cookie stays when it is a good one, so that two tabs do not shut each other out."""
        cookie = cookie if cookie in self._passes else secrets.token_urlsafe(32)
        value = secrets.token_urlsafe(32)
        self._passes.setdefault(cookie, set()).add(value)
        return cookie, value

    def holds(self, cookie, value):
        return any(_same(value, each) for each in self._passes.get(cookie or '', ()))

    def address(self, cookie, work, role):
        now = self.clock()
        self._addresses = {key: row for key, row in self._addresses.items() if now - row[3] < ADDRESS_SECONDS}
        for key, row in self._addresses.items():
            if row[:3] == [cookie, work, role]:
                row[3] = now
                return key
        key = secrets.token_urlsafe(24)
        self._addresses[key] = [cookie, work, role, now]
        return key

    def at(self, cookie, key):
        row = self._addresses.get(key)
        if row is None or not cookie or not _same(cookie, row[0]) or self.clock() - row[3] >= ADDRESS_SECONDS:
            return None
        row[3] = self.clock()
        return row[1], row[2]


class Watch:
    """When to lock without being asked. `pages()`: how many pages of this computer are open."""

    def __init__(self, folder, pages, *, steady=time.monotonic, wall=time.time):
        self.folder, self.pages, self.steady, self.wall = folder, pages, steady, wall
        self.used()
        self._seen = self.steady()
        self._last = self.steady(), self.wall()

    def used(self):
        self._used = self.steady()

    def due(self):
        """Asked every few seconds. A sleep shows as time the wall clock has and the steady one has not, or as a gap in both."""
        now, wall = self.steady(), self.wall()
        slept = max(now - self._last[0], wall - self._last[1]) > SLEPT_SECONDS
        self._last = now, wall
        if self.pages():
            self._seen = now
        return not self.folder.locked() and (slept or now - self._used >= UNUSED_SECONDS or now - self._seen >= NO_PAGE_SECONDS)


def span(header, size):
    """(first, last) of a Range header, None without one, False when it cannot be met."""
    found = re.fullmatch(r'bytes=(\d*)-(\d*)', (header or '').strip())
    if not found or found[1] == found[2] == '':
        return None
    if found[1] == '':
        first, last = max(0, size - int(found[2])), size - 1
    else:
        first, last = int(found[1]), min(size - 1, int(found[2]) if found[2] else size - 1)
    return (first, last) if first <= last else False


def add(routes, folder, gate, watch, tell, available=None, moves=None):
    """`tell()` says to the pages of this computer that they should ask again; `available()` why it cannot be used here."""
    from aiohttp import web
    from . import private_vault as vaults
    from .private_folder import Refused

    def answer(value, status=200, **more):
        return web.json_response(value, status=status, headers=dict(HEADERS, **more))

    def lock():
        gate.end()
        folder.lock()

    def route(method, path, *, unlocked=False, uses=True, most=MOST_BODY, before=None):
        """`before(request)`: what refuses it before its body is read, or None."""
        def made(handler):
            async def guarded(request):
                if not here(request):
                    return web.Response(status=404, headers={'Cache-Control': 'no-store'})
                if unlocked and (folder.locked() or not gate.holds(request.cookies.get(COOKIE), request.headers.get(PASS, ''))):
                    return answer(dict(error='locked'), 423)
                if before is not None and (error := before(request)):
                    return answer(dict(error=error), STATUS[error])
                body = {}
                if request.method == 'POST':
                    if request.content_type != 'application/json':
                        return answer(dict(error='json'), 415)
                    data = await request.content.read(most + 1)
                    while len(data) <= most and (more := await request.content.read(most + 1)):
                        data += more
                    try:
                        body = json.loads(data) if len(data) <= most else None
                    except ValueError:
                        body = None
                    if not isinstance(body, dict):
                        return answer(dict(error='json'), 400)
                if unlocked and uses:
                    watch.used()
                try:
                    return await handler(request, body)
                except vaults.Locked:
                    return answer(dict(error='locked'), 423)
                except vaults.Busy:
                    return answer(dict(error='busy', wait_s=1), 429)
                except (vaults.KeysChanged, vaults.Damaged) as error:
                    return answer(dict(error='keys_changed' if isinstance(error, vaults.KeysChanged) else 'damaged'), 409)
                except Refused as error:
                    value = dict(error=error.error)
                    if error.wait is not None:
                        value['wait_s'] = error.wait
                    if error.what is not None:
                        value['what'] = error.what
                    if error.count is not None:
                        value['count'] = error.count
                    return answer(value, STATUS.get(error.error, 400))
                except OSError as error:
                    logging.warning('[FreeVideo] The private folder: %s', type(error).__name__)     # never a path or a name
                    return answer(dict(error='disk'), 507 if getattr(error, 'errno', None) == 28 else 500)
            routes.route(method, ROOT + path)(guarded)
            return handler
        return made

    def text(body, name):
        value = body.get(name)
        if not isinstance(value, str) or len(value) > 4000:
            raise Refused('unusable')
        return value

    def begun(request):
        if folder.locked():         # by another page, while this one's password was looked at: what it would get now would open the folder later on
            raise vaults.Locked
        watch.used()
        cookie, value = gate.begin(request.cookies.get(COOKIE))
        response = answer({'pass': value})
        response.set_cookie(COOKIE, cookie, path=ROOT, httponly=True, samesite='Strict')
        return response

    def shown(record, cookie, standing=()):
        value = folder.shown(record)
        if record.get('was') in standing:       # its original: another program has it open, and it is removed again and again
            value['original_left'] = True
        for role in ('thumb', 'video', 'picture', 'sound'):
            if role in record['files']:
                value[role] = '%s/file/%s' % (ROOT, gate.address(cookie, record['id'], role))
        return value

    @route('GET', '/status')
    async def status(request, body):
        why = await asyncio.to_thread(available) if available else None      # it may start a program and wait for it
        if why:
            return answer(dict(available=False, **why))
        value = await asyncio.to_thread(folder.status)
        # Another page of this computer unlocked it; this one has no pass and asks for the password.
        if not gate.holds(request.cookies.get(COOKIE), request.headers.get(PASS, '')):
            value['locked'] = True
            value.pop('count', None)
            value.pop('damaged', None)
        response = answer(dict(value, available=True, on=False))      # `on`: films made privately, which this version has not
        mark = await asyncio.to_thread(folder.moved)
        if mark and request.cookies.get(SEEN) != mark:      # each browser of this computer once
            response.headers['Clear-Site-Data'] = '"cache"'     # and nothing else of its own: drafts and sign-in stay
            response.set_cookie(SEEN, mark, path=ROOT, httponly=True, samesite='Strict', max_age=400 * 86400)
        return response

    @route('POST', '/make')
    async def make(request, body):
        if available and await asyncio.to_thread(available):
            raise Refused('not_available')
        await asyncio.to_thread(folder.make, text(body, 'password'))
        return begun(request)

    @route('POST', '/unlock')
    async def unlock(request, body):
        await asyncio.to_thread(folder.unlock, text(body, 'password'))
        return begun(request)

    @route('POST', '/lock')
    async def lock_now(request, body):
        lock()
        return answer({})

    @route('POST', '/password', unlocked=True)
    async def password(request, body):
        await asyncio.to_thread(folder.new_password, text(body, 'old'), text(body, 'new'), body.get('renew') is True)
        return answer(folder.renewal() if body.get('renew') is True else {})

    @route('GET', '/renew', unlocked=True, uses=False)
    async def renewal(request, body):
        return answer(folder.renewal())

    @route('POST', '/remove', unlocked=True)
    async def remove(request, body):
        if 'lose' in body:      # the files that cannot be opened, as many as `broken_files` said
            lose = body['lose']
            await asyncio.to_thread(folder.remove, text(body, 'password'), lose if type(lose) is int else 0)
        else:
            await asyncio.to_thread(folder.remove)
        gate.end()
        return answer({})

    @route('GET', '/works', unlocked=True)
    async def works(request, body):
        rows, after = folder.works(request.query.get('deleted') == '1', request.query.get('after'))
        cookie = request.cookies.get(COOKIE)
        standing = await asyncio.to_thread(moves.standing) if moves is not None else ()
        if left := {record.get('was') for record in rows} & set(standing):
            await asyncio.to_thread(moves.remove_left, left)
        return answer(dict(works=[shown(record, cookie, standing) for record in rows], next=after))

    @route('POST', '/works/{id:[0-9a-f]{32}}', unlocked=True)
    async def change(request, body):
        changes = {key: body[key] for key, kind in (('name', str), ('favourite', bool), ('deleted', bool)) if type(body.get(key)) is kind}
        record = await asyncio.to_thread(lambda: folder.change(request.match_info['id'], **changes))
        return answer(shown(record, request.cookies.get(COOKIE)))

    @route('POST', '/works/{id:[0-9a-f]{32}}/purge', unlocked=True)
    async def purge(request, body):
        await asyncio.to_thread(folder.purge, request.match_info['id'])
        return answer({})

    @route('POST', '/in')
    async def bring_in(request, body):
        wanted = body.get('works')
        if (not isinstance(wanted, list) or not 0 < len(wanted) <= MOST_MOVED or not all(isinstance(each, str) and WORK.fullmatch(each) for each in wanted)
                or moves is None):
            raise Refused('json')
        if not folder.made():
            raise Refused('not_made')
        await asyncio.to_thread(folder.ready)
        # The pictures the browser kept of them while they were ordinary works go with the next /status, which a page asks after it moved
        # some and when its library opens: also where it was closed, or this service ended, in the middle of several.
        await asyncio.to_thread(folder.moved, secrets.token_hex(8))
        rows = []
        for each in dict.fromkeys(wanted):      # one after the other: each is read twice, and the disk is one
            rows.append(await asyncio.to_thread(moves.bring_in, each, body.get('anyway') is True))
        # Another than while they were moved, for a page may have asked meanwhile. Where all stayed the one before is not put back: another
        # page may be moving some at the same time, and its mark would go with it.
        if any(row['ok'] for row in rows):
            await asyncio.to_thread(folder.moved, secrets.token_hex(8))
        return answer(dict(works=rows))

    @route('POST', '/works/{id:[0-9a-f]{32}}/out', unlocked=True)
    async def take_out(request, body):
        if moves is None:
            raise Refused('unsupported')
        return answer(dict(work=await asyncio.to_thread(moves.take_out, request.match_info['id'])))

    @route('GET', '/file/{address:[A-Za-z0-9_-]{32}}')
    async def file(request, body):
        found = None if folder.locked() else gate.at(request.cookies.get(COOKIE), request.match_info['address'])
        if found is None:
            raise Refused('gone')
        watch.used()
        stream, kind, _ = await asyncio.to_thread(folder.open, *found)
        return await sent(request, stream, kind)

    async def sent(request, stream, kind):
        """The whole of it or the part asked for."""
        response = None
        try:
            size = stream.size
            part = span(request.headers.get('Range'), size)
            headers = dict(HEADERS, **{'Accept-Ranges': 'bytes', 'Content-Type': kind, 'Content-Security-Policy': "default-src 'none'; sandbox"})
            if part is False:
                return web.Response(status=416, headers=dict(HEADERS, **{'Content-Range': 'bytes */%d' % size}))
            first, last = part or (0, size - 1)
            if part:
                headers['Content-Range'] = 'bytes %d-%d/%d' % (first, last, size)
            response = web.StreamResponse(status=206 if part else 200, headers=headers)
            response.content_length = last - first + 1
            await response.prepare(request)
            stream.seek(first)
            left = last - first + 1

            def some(most):
                buffer = bytearray(most)
                view, got = memoryview(buffer), 0
                while got < most and (count := stream.readinto(view[got:])):
                    got += count
                return bytes(view[:got])
            while left:
                data = await asyncio.to_thread(some, min(left, CHUNK))
                if not data:
                    break
                await response.write(data)
                watch.used()        # a film being watched is use
                left -= len(data)
            await response.write_eof()
            return response
        except Exception as error:      # noqa: BLE001
            if response is None or not response.prepared:
                raise
            # Locked while it was sent, or the drive failed: the rest does not come, and no second answer within the film.
            if not folder.locked() and not isinstance(error, ConnectionError):
                logging.warning('[FreeVideo] A file of the private folder was not sent whole: %s', type(error).__name__)
            if request.transport is not None:
                request.transport.abort()
            return response
        finally:
            stream.close()

    async def removing():
        try:
            await asyncio.to_thread(moves.remove_left)
        except Exception as error:      # noqa: BLE001
            logging.warning('[FreeVideo] Removing the originals of films that were moved: %s', type(error).__name__)

    async def ticking():
        turn, left = 0, None
        while True:
            await asyncio.sleep(TICK)
            turn += 1
            if moves is not None and turn % LEFT_TICKS == 0 and (left is None or left.done()):
                left = asyncio.create_task(removing())      # beside the watch: it can take minutes, and the folder has to lock meanwhile
            try:
                if watch.due():
                    lock()
            except Exception:       # noqa: BLE001
                logging.warning('[FreeVideo] The private folder is locked: its watch failed')
                lock()
    return lock, ticking


def register():
    from . import host, private_vault
    from .paths import data_root
    from .private_folder import Folder
    server = host.server()
    if not enabled() or server is None or getattr(server, '_freevideo_private', None) is not None:
        return
    pages = getattr(server, 'local_pages', None)

    def available():
        if pages is None:
            return dict(why='own_comfyui')
        return None if private_vault.available() else dict(why='no_library')

    def tell():
        if pages is not None:
            server.tell_local('private')
    folder, gate = Folder(data_root() / 'private', changed=tell), Gate()
    server._freevideo_private = folder
    watch = Watch(folder, lambda: len(pages or ()))
    from .private_moves import Moves
    from . import private_refs
    moves = Moves(folder, lambda: host.folders().get_output_directory(), queue=lambda: getattr(server, 'prompt_queue', None),
                  canvases=private_refs.canvas_path, inputs=private_refs.context, images=lambda: getattr(server, '_freevideo_image_gen', None))
    lock, ticking = add(server.routes, folder, gate, watch, tell, available=available, moves=moves)
    if pages is None:
        return

    async def begin(app):
        await asyncio.to_thread(folder.vault.clear_run)
        app['private_watch'] = asyncio.create_task(ticking())

    async def end(app):
        app['private_watch'].cancel()
        lock()
    server.app.on_startup.append(begin)
    server.app.on_shutdown.append(end)
