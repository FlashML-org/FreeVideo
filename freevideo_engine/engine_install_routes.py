"""What the page reads of the first start's engine install, and the retry it presses (engine_install.py has the process).

GET  /freevideo/engine-install        {state, step, done, total, reason, disk}   absent|installing|ready|failed
POST /freevideo/engine-install/retry  the same, after starting the install again (only from failed or absent)

A failed install is started once more by itself the first time the page asks; the person's own Retry is every one after.
Only a page service the launcher gave its engine folder to answers (`engine` in the application); any other answers
{state: 'ready'} so the page reads it as nothing to wait for.
"""
from aiohttp import web

from . import engine_install, log_tail

DISK_WORDS = ('no space left', 'not enough space', 'not enough disk', 'disk full', 'errno 28', 'os error 112')


def disk_full(engine):
    """Whether the install's log ends with a disk-space error (its last lines only)."""
    try:
        text = log_tail.tail(engine_install.log_path(engine).read_text(encoding='utf-8', errors='replace'), 6000).lower()
        text = text.replace('host is down (os error 112)', '')      # the same number on Linux: the source does not answer
    except OSError:
        return False
    return any(word in text for word in DISK_WORDS)


def answer(app, *, press=False):
    """The record for the page. `press`: the person's Retry (starts the install whatever the automatic one did)."""
    engine = app.get('engine')
    if not engine:
        return dict(state='ready', step='', done=0, total=0, reason=None, disk=False)
    record = engine_install.read(engine)
    if record['state'] == 'ready':
        engine_install.mark_auto(engine, False)
    elif record['state'] in ('failed', 'absent') and (press or (record['state'] == 'failed' and not engine_install.auto_used(engine))):
        if not press:
            engine_install.mark_auto(engine, True)
        try:
            record = engine_install.start(engine, app.get('engine_python'), source=app.get('engine_source'))
        except OSError:
            record = engine_install.read(engine)
    return dict(record, disk=record['state'] == 'failed' and disk_full(engine))


def register(routes):
    @routes.get('/freevideo/engine-install')
    async def read(request):
        return web.json_response(answer(request.app), headers={'Cache-Control': 'no-store'})

    @routes.post('/freevideo/engine-install/retry')
    async def retry(request):
        return web.json_response(answer(request.app, press=True), headers={'Cache-Control': 'no-store'})
